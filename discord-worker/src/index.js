// Cloudflare Worker: responde NA HORA aos comandos de barra do bot de avisos (/ach, /shutdown, /game…).
//
// Só responde: não grava nada e não guarda nenhum token. A resposta (visível no canal) traz o
// comando equivalente num bloco ```text; o sync do GitHub Actions (scripts/discord_warnings_sync.py)
// lê esse bloco, aplica no unobtainable_warnings.json e reage com ✅. O app lê o feed de hora em hora.
//
// Variáveis (wrangler.toml, nenhuma secreta): DISCORD_PUBLIC_KEY, DISCORD_APPLICATION_ID,
// ADMIN_USER_IDS (vírgulas), ADMIN_ROLE_ID (opcional), ADMIN_CHANNEL_ID, FEED_URL, GITHUB_REPO.
// Secret opcional GITHUB_DISPATCH_TOKEN (fine-grained, só "Actions: write" neste repositório):
// depois de cada comando que altera o feed, o Worker dispara o sync na hora em vez de esperar o
// agendamento do GitHub (que pode atrasar horas).

// Modelo do feed (version 2): obtenção por conquista (notifica quem não tem a conquista),
// shutdown do jogo com data (notifica quem não tem 100%) e tags de conquista (nunca notificam).
const OBTAINABILITY = ["unobtainable", "possibly_obtainable", "broken_but_obtainable"];
const BUILTIN_TAGS = ["mp_required", "dlc_required", "unavailable", "developer_required", "date_sensitive"];
// `shutdown` não é tag de classificação: tem bloco próprio (/shutdown).
const NOT_TAGS = [...OBTAINABILITY, "unobtainable_100", "partial_broken", "servers_shutdown", "shutdown", "shut_down"];
const TAG_KEY = /^[a-z][a-z0-9_]{1,31}$/;
// Sets Oficiais (feed `official_sets`, mesmas regras do sync).
const SET_TAGS = ["franchise", "developer", "others"];
const SET_COLORS = ["emerald", "amber", "violet", "sky", "rose", "orange"];
// Sets Oficiais são numerados pelo bot em ordem de criação.
const SET_ID = /^[1-9][0-9]{0,5}$/;
const SET_TEXT_KEYS = ["name_en", "name_pt", "name_es", "desc_en", "desc_pt", "desc_es"];
// Badges do Perfil (feed `badges`): criadas e atribuídas só por admins; a imagem é um anexo do Discord.
const BADGE_TEXT_KEYS = ["name_en", "name_pt", "name_es", "desc_en", "desc_pt", "desc_es"];
const BADGE_MAX_IMAGE_BYTES = 256 * 1024;
const BADGE_IMAGE_TYPES = { png: ["image/png"], webp: ["image/webp"], jpg: ["image/jpeg"], jpeg: ["image/jpeg"], gif: ["image/gif"] };
const BADGE_IMAGE_HOSTS = ["cdn.discordapp.com", "media.discordapp.net"];

/** URL do anexo do CDN do Discord, normalizada (nomes com espaço, acento, parênteses etc. valem). */
function discordAttachmentUrl(raw) {
  let u;
  try {
    u = new URL(String(raw));
  } catch {
    return null;
  }
  if (u.protocol !== "https:" || !BADGE_IMAGE_HOSTS.includes(u.hostname) || u.port || u.username || u.password) return null;
  // Anexos de comandos de barra costumam vir em /ephemeral-attachments/<app>/<id>/<arquivo>.
  if (!/^\/(ephemeral-)?attachments\//.test(u.pathname)) return null;
  return u.href.length <= 1500 && !/\s/.test(u.href) ? u.href : null;
}
const EPHEMERAL = 64;

// Tipos de interação/resposta do Discord.
const PING = 1, COMMAND = 2, AUTOCOMPLETE = 4;
const PONG = 1, MESSAGE = 4, AUTOCOMPLETE_RESULT = 8;

// ---------------------------------------------------------------- assinatura (Ed25519)

function hexToBytes(hex) {
  const out = new Uint8Array(hex.length / 2);
  for (let i = 0; i < out.length; i++) out[i] = parseInt(hex.substr(i * 2, 2), 16);
  return out;
}

let keyCache = null;
async function publicKey(hex) {
  if (keyCache?.hex === hex) return keyCache.key;
  let key;
  try {
    key = await crypto.subtle.importKey("raw", hexToBytes(hex), { name: "Ed25519" }, false, ["verify"]);
  } catch {
    // Runtimes antigos do Workers usam o nome NODE-ED25519.
    key = await crypto.subtle.importKey("raw", hexToBytes(hex), { name: "NODE-ED25519", namedCurve: "NODE-ED25519" }, false, ["verify"]);
  }
  keyCache = { hex, key };
  return key;
}

export async function verify(request, body, publicKeyHex) {
  const signature = request.headers.get("X-Signature-Ed25519");
  const timestamp = request.headers.get("X-Signature-Timestamp");
  if (!signature || !timestamp || !/^[0-9a-f]+$/i.test(signature)) return false;
  const key = await publicKey(publicKeyHex);
  const algorithm = key.algorithm.name === "Ed25519" ? { name: "Ed25519" } : { name: "NODE-ED25519" };
  return crypto.subtle.verify(algorithm, key, hexToBytes(signature), new TextEncoder().encode(timestamp + body));
}

// ---------------------------------------------------------------- feed (só leitura, para validar e /show)

let feedCache = { at: 0, data: null };
async function loadFeed(url) {
  if (feedCache.data && Date.now() - feedCache.at < 60_000) return feedCache.data;
  try {
    const res = await fetch(url, { cf: { cacheTtl: 60 } });
    if (res.ok) feedCache = { at: Date.now(), data: await res.json() };
  } catch {
    /* sem feed: valida só o formato */
  }
  return feedCache.data ?? { games: {}, tags: {} };
}

/** Tags oficiais + as que os admins já usaram (feed.tags). */
const allTags = (feed) => [...BUILTIN_TAGS, ...Object.keys(feed.tags ?? {}).filter((k) => !BUILTIN_TAGS.includes(k)).sort()];

// ---------------------------------------------------------------- respostas

const json = (data) => new Response(JSON.stringify(data), { headers: { "content-type": "application/json" } });
const reply = (content, ephemeral = true) =>
  json({ type: MESSAGE, data: { content: content.slice(0, 1990), flags: ephemeral ? EPHEMERAL : 0, allowed_mentions: { parse: [] } } });

class UserError extends Error {}

/** Opções do comando → { nome: valor }, incluindo subcomando (/tag add …). */
function optionsOf(data) {
  let opts = data.options ?? [];
  let sub = null;
  if (opts.length === 1 && opts[0].type === 1) {
    sub = opts[0].name;
    opts = opts[0].options ?? [];
  }
  return { sub, values: Object.fromEntries(opts.map((o) => [o.name, o.value])) };
}

/** Texto seguro para dentro do bloco: uma linha, sem ``` (que fecharia o bloco). */
const clean = (v) => String(v ?? "").replace(/```/g, "'''").replace(/\s+/g, " ").trim();
const quoteOpt = (k, v) => (/\s/.test(v) ? `${k}="${v.replace(/"/g, "'")}"` : `${k}=${v}`);

function appIdOf(v) {
  const s = String(v ?? "").trim();
  if (!/^\d+$/.test(s) || Number(s) <= 0) throw new UserError(`\`${s}\` is not a Steam AppID (numbers only).`);
  return String(Number(s));
}

function obtainabilityOf(v) {
  const o = clean(v).toLowerCase();
  if (o === "none" || o === "fixed" || OBTAINABILITY.includes(o)) return o;
  throw new UserError(`Unknown obtainability \`${o}\`. Use: ${OBTAINABILITY.join(", ")} or none.`);
}

/** "a, B-c" → "a,b_c". Chave nova é aceita (o sync cria o nome dela). */
function tagListOf(v, field) {
  const keys = clean(v)
    .split(",")
    .map((t) => t.trim().toLowerCase().replace(/[\s-]+/g, "_"))
    .filter(Boolean);
  for (const k of keys) {
    if (NOT_TAGS.includes(k)) throw new UserError(`\`${k}\` is not a tag. Use \`obtainability\` or /shutdown instead.`);
    if (!TAG_KEY.test(k)) throw new UserError(`\`${field}\`: tag \`${k}\` must use lowercase letters, numbers and _ (2–32 chars), starting with a letter.`);
  }
  return [...new Set(keys)].join(",");
}

function textLines(values) {
  const lines = [];
  if (clean(values.en)) lines.push(`en: ${clean(values.en)}`);
  if (clean(values.pt)) lines.push(`pt: ${clean(values.pt)}`);
  return lines;
}

/** " ACH_1 ; ACH_2 ; ACH_1 " → ["ACH_1", "ACH_2"] (também aceita vírgula). */
/** " Pedro Approbato ; ACH_2 " → ["Pedro Approbato", "ACH_2"]: separa SÓ por `;` e apara as pontas. */
export function splitTargets(v) {
  const out = [];
  for (const part of String(v ?? "").replace(/```/g, "").split(";")) {
    const t = part.trim();
    if (t && !out.includes(t)) out.push(t);
  }
  return out;
}

/** Alvo de conquistas → texto do comando: "all", "none" (se permitido) ou "ACH_1;ACH_2". */
function targetsOf(v, field, { allowNone = false } = {}) {
  // Sem `clean()`: os espaços dentro de cada nome precisam chegar iguais ao sync.
  const raw = String(v ?? "").replace(/[\r\n]+/g, " ").trim();
  const low = raw.toLowerCase();
  if (low === "all") return "all";
  if (allowNone && (low === "none" || low === "")) return "none";
  const names = splitTargets(raw);
  if (!names.length) throw new UserError(`\`${field}\`: give at least one API name (several with \`;\`, e.g. \`ACH_1;ACH_2\`) or \`all\`.`);
  // Espaços dentro do nome valem ("Pedro Approbato"); só `;` separa conquistas.
  const bad = names.find((n) => /[|"=]/.test(n) || n.length > 100);
  if (bad) throw new UserError(`\`${field}\`: \`${bad}\` can't contain \`|\`, \`"\` or \`=\`. Separate API names with \`;\`.`);
  return names.join(";");
}

/** SteamID64 de conta individual (17 dígitos, 7656119…). Texto: o número não cabe em Number. */
export function steamId64Of(v) {
  const s = String(v ?? "").trim();
  if (!/^7656119\d{10}$/.test(s)) throw new UserError(`\`${clean(s)}\` is not a SteamID64 (17 digits starting with 7656119).`);
  return s;
}

/**
 * Comandos de texto que `/apply` aceita (os que mudam o feed). O Discord só entrega o texto de
 * mensagens comuns ao bot com o "Message Content Intent"; pelo /apply o texto chega como opção
 * e volta no bloco que o sync lê, então funciona sempre.
 */
const APPLY_COMMANDS = [
  "ach", "setwarning", "clearwarning", "fix", "fixed", "cleartags", "clear_tags", "notags",
  "shutdown", "setshutdown", "removeshutdown", "remove", "tag",
  "allowflagger", "addflagger", "removeflagger", "delflagger", "set", "badge", "depot",
];

/** Número de depot: só dígitos, 1..4294967295. */
export function depotIdOf(v) {
  const id = clean(v);
  if (!/^\d{1,10}$/.test(id) || Number(id) <= 0 || Number(id) > 4294967295) throw new UserError("`depot_id` must be the depot number (digits only).");
  return String(Number(id));
}

/** Manifest (`download_depot <app> <depot> <manifest>`): 1–20 dígitos, cabe em u64. Fica como texto. */
export function manifestIdOf(v) {
  const id = clean(v);
  if (!/^\d{1,20}$/.test(id) || BigInt(id) <= 0n || BigInt(id) > 18446744073709551615n) throw new UserError("`manifest` must be the manifest number (digits only).");
  return BigInt(id).toString();
}

/**
 * `depot_id` do /depot: o número, ou a linha do console colada inteira
 * (`download_depot <appid> <depot> [manifest]`) → { app, depot, manifest }.
 */
export function depotRefOf(appid, depotField, manifestField) {
  const app = appIdOf(appid);
  const raw = clean(depotField);
  const m = raw.match(/^download_depot\s+(\d+)\s+(\d+)(?:\s+(\d+))?$/i);
  if (m && String(Number(m[1])) !== String(app)) throw new UserError(`The pasted line is for AppID ${m[1]}, not ${app}.`);
  const depot = depotIdOf(m ? m[2] : raw);
  const manifestRaw = clean(manifestField) || (m && m[3]) || "";
  return { app, depot, manifest: manifestRaw ? manifestIdOf(manifestRaw) : "" };
}

/** Texto colado no /apply (ex.: o comando do Flag mode do app) → o mesmo comando, validado. */
export function applyTextOf(v) {
  // Uma linha só (opção de texto do Discord); notas vão em `| en="…" | pt="…"`.
  let text = String(v ?? "").replace(/```/g, "'".repeat(3)).replace(/[\r\n]+/g, " ").trim();
  if (!text) throw new UserError("Paste a command, e.g. `!ach 220 apiname=ACH_1 obtainability=unobtainable`.");
  if (!text.startsWith("!")) text = `!${text}`;
  const name = text.slice(1).split(/\s+/)[0].toLowerCase();
  if (!APPLY_COMMANDS.includes(name)) {
    throw new UserError(`\`!${clean(name)}\` can't be used with /apply. Use: ${APPLY_COMMANDS.map((c) => `!${c}`).join(", ")}.`);
  }
  if (text.length > 1800) throw new UserError("The command is too long for one message.");
  return text;
}

function setIdOf(v) {
  const id = clean(v).replace(/^#/, "");
  if (!SET_ID.test(id)) throw new UserError(`\`${clean(v)}\` is not a set number. Use the number from /set list, e.g. \`3\`.`);
  return String(Number(id));
}

/** "400, 620;220 400" → "400,620,220". */
export function setAppsOf(v) {
  const ids = [];
  for (const part of String(v ?? "").split(/[\s,;]+/).filter(Boolean)) {
    if (!/^\d+$/.test(part) || Number(part) <= 0 || Number(part) > 4294967295) throw new UserError(`\`${clean(part)}\` is not a Steam AppID.`);
    const id = String(Number(part));
    if (!ids.includes(id)) ids.push(id);
  }
  if (!ids.length) throw new UserError("`apps`: give at least one AppID, e.g. `400, 620`.");
  return ids.join(",");
}

/** /set create|edit|addgames|removegames|refresh|delete → `!set …` (list/show são respondidos aqui).
 *  O create não tem número: o bot numera em ordem de criação. */
function setTextOf(sub, values) {
  const head = [sub === "create" ? "!set create" : `!set ${sub} ${setIdOf(values.id)}`];
  if (sub === "delete" || sub === "refresh") return head[0];
  if (sub === "addgames" || sub === "removegames") return `${head[0]} apps=${setAppsOf(values.apps)}`;
  if (values.tag !== undefined) {
    const tag = clean(values.tag).toLowerCase();
    if (!SET_TAGS.includes(tag)) throw new UserError(`\`tag\` must be one of: ${SET_TAGS.join(", ")}.`);
    head.push(`tag=${tag}`);
  }
  if (values.color !== undefined) {
    const color = clean(values.color).toLowerCase();
    if (!SET_COLORS.includes(color)) throw new UserError(`\`color\` must be one of: ${SET_COLORS.join(", ")}.`);
    head.push(`color=${color}`);
  }
  if (values.order !== undefined && values.order !== null) head.push(`order=${Math.trunc(Number(values.order))}`);
  if (clean(values.apps)) head.push(`apps=${setAppsOf(values.apps)}`);
  if (clean(values.cover)) {
    const cover = clean(values.cover).toLowerCase();
    head.push(`cover=${cover === "none" || cover === "random" ? "none" : setAppsOf(cover).split(",")[0]}`);
  }
  for (const key of SET_TEXT_KEYS) {
    const text = clean(values[key]);
    if (text) head.push(quoteOpt(key, text.replace(/\|/g, "/")));
  }
  if (sub === "create") {
    const missing = ["tag", "apps", "name_en"].filter((k) => !clean(values[k]));
    if (missing.length) throw new UserError(`/set create needs ${missing.map((m) => `\`${m}\``).join(", ")}.`);
  } else if (head.length === 1) {
    throw new UserError("Nothing to change: set `tag`, `apps`, `cover`, a name, a description, `color` or `order`.");
  }
  return head.join(" ");
}

function badgeIdOf(v) {
  const id = clean(v).replace(/^#/, "");
  if (!SET_ID.test(id)) throw new UserError(`\`${clean(v)}\` is not a badge number. Use the number from /badge list, e.g. \`3\`.`);
  return String(Number(id));
}

/** Anexo do Discord (data.resolved.attachments[id]) → URL do CDN, depois de validar tipo e tamanho. */
export function badgeImageOf(attachmentId, resolved) {
  const att = resolved?.attachments?.[attachmentId];
  if (!att) throw new UserError("`image`: attach the badge image to the command.");
  const ext = String(att.filename ?? "").toLowerCase().match(/\.([a-z0-9]+)$/)?.[1];
  if (!ext || !BADGE_IMAGE_TYPES[ext]) throw new UserError("`image` must be a png, webp, jpg or gif file.");
  if (att.content_type && !BADGE_IMAGE_TYPES[ext].includes(String(att.content_type).split(";")[0].toLowerCase())) {
    throw new UserError("`image` must be a png, webp, jpg or gif file.");
  }
  if (!(Number(att.size) > 0) || Number(att.size) > BADGE_MAX_IMAGE_BYTES) {
    throw new UserError(`\`image\` is too big: ${BADGE_MAX_IMAGE_BYTES / 1024} KB at most (it is shown small in the app).`);
  }
  const url = discordAttachmentUrl(att.url);
  if (!url) throw new UserError("`image` must be a file attached in Discord.");
  return url;
}

/** /badge create|edit|give|remove|delete → `!badge …` (list/show são respondidos aqui). O create não tem
 *  número: o bot numera em ordem de criação. */
function badgeTextOf(sub, values, resolved) {
  if (sub === "create") {
    if (!clean(values.name_en)) throw new UserError("/badge create needs `name_en`.");
    if (!values.image) throw new UserError("/badge create needs the `image` (attach a file).");
  }
  const head = [sub === "create" ? "!badge create" : `!badge ${sub} ${badgeIdOf(values.id)}`];
  if (sub === "delete") return head[0];
  if (sub === "give" || sub === "remove") return `${head[0]} steam_id=${steamId64Of(values.steam_id)}`;
  if (values.order !== undefined && values.order !== null) head.push(`order=${Math.trunc(Number(values.order))}`);
  for (const key of BADGE_TEXT_KEYS) {
    const text = clean(values[key]);
    if (!text) continue;
    if (text.length > (key.startsWith("name") ? 40 : 200)) throw new UserError(`\`${key}\` is too long (${key.startsWith("name") ? 40 : 200} characters max).`);
    head.push(quoteOpt(key, text.replace(/\|/g, "/")));
  }
  if (values.image) head.push(`image_url=${badgeImageOf(values.image, resolved)}`);
  if (sub === "edit" && head.length === 1) throw new UserError("Nothing to change: set a name, a description, `order` or a new `image`.");
  return head.join(" ");
}

/** Respostas de /badge list e /badge show (só leitura do feed publicado). */
export function badgeInfo(sub, values, feed) {
  const badges = feed.badges ?? {};
  if (sub === "list") {
    const ids = Object.keys(badges).sort((a, b) => (badges[a].order ?? 0) - (badges[b].order ?? 0) || Number(a) - Number(b));
    if (!ids.length) return "No badges yet. Create one with `/badge create`.";
    return `**Badges** (${ids.length})\n` + ids.map((id) => `\`#${id}\` ${badges[id].name_en || id} — ${(badges[id].steam_ids ?? []).length} players · order ${badges[id].order ?? 0}`).join("\n");
  }
  const id = badgeIdOf(values.id);
  if (!badges[id]) return `Badge \`#${id}\` doesn't exist (/badge list). Changes from the last minute may not be published yet.`;
  const text = JSON.stringify({ [id]: badges[id] }, null, 2);
  return "```json\n" + (text.length > 1900 ? text.slice(0, 1880) + "\n…" : text) + "\n```";
}

/** Respostas de /set list e /set show (só leitura do feed publicado). */
export function setInfo(sub, values, feed) {
  const sets = feed.official_sets;
  if (sub === "list") {
    if (!sets) return "No Official Sets published yet: the app shows its built-in ones. The first `/set` change publishes them so they can be edited.";
    const ids = Object.keys(sets).sort((a, b) => (sets[a].order ?? 0) - (sets[b].order ?? 0) || Number(a) - Number(b) || a.localeCompare(b));
    if (!ids.length) return "No Official Sets.";
    const lines = ids.map((id) => {
      const cover = sets[id].cover ? ` · cover ${sets[id].cover}` : "";
      return `\`#${id}\` [${sets[id].tag || "others"}] ${sets[id].name_en || id} — ${(sets[id].app_ids ?? []).length} games${cover}`;
    });
    return `**Official Sets** (${ids.length})\n` + lines.join("\n");
  }
  const id = setIdOf(values.id);
  if (!sets?.[id]) return `Official Set \`#${id}\` doesn't exist (/set list). Changes from the last minute may not be published yet.`;
  const text = JSON.stringify({ [id]: sets[id] }, null, 2);
  return "```json\n" + (text.length > 1900 ? text.slice(0, 1880) + "\n…" : text) + "\n```";
}

/** Comando de barra → comando de texto equivalente (o que o sync aplica). */
export function toTextCommand(name, sub, values, feed, resolved) {
  switch (name) {
    case "ach": {
      // Forma nomeada: o sync lê `apiname=` até o próximo parâmetro (nomes podem ter espaço).
      const head = [`!ach ${appIdOf(values.appid)}`, `apiname=${targetsOf(values.api_name, "api_name")}`];
      if (values.obtainability !== undefined) head.push(`obtainability=${obtainabilityOf(values.obtainability)}`);
      for (const [opt, field] of [["add", "add_tags"], ["del", "remove_tags"]]) {
        if (clean(values[field])) head.push(`${opt}=${tagListOf(values[field], field)}`);
      }
      if (clean(values.date)) {
        const when = clean(values.date).toLowerCase();
        if (when !== "none" && !/^\d{4}-\d{2}-\d{2}$/.test(when)) throw new UserError("`date` must be YYYY-MM-DD (or `none`).");
        head.push(`date=${when}`);
      }
      if (clean(values.frequency)) {
        const freq = clean(values.frequency).toLowerCase();
        if (freq !== "once" && freq !== "yearly") throw new UserError("`frequency` must be once or yearly.");
        head.push(`frequency=${freq}`);
      }
      if (values.dlc_app_id !== undefined && values.dlc_app_id !== null && String(values.dlc_app_id).trim() !== "") {
        const id = String(values.dlc_app_id).trim();
        if (!/^\d+$/.test(id) || Number(id) <= 0 || Number(id) > 4294967295) throw new UserError("`dlc_app_id` must be the DLC's Steam AppID.");
        head.push(`dlc_app_id=${Number(id)}`);
      }
      if (head.length === 2 && !textLines(values).length) {
        throw new UserError("Nothing to change: set `obtainability`, tags or a note. (Shutdowns use /shutdown.)");
      }
      return [head.join(" "), ...textLines(values)].join("\n");
    }
    case "shutdown": {
      const when = clean(values.date).toLowerCase() || "now";
      if (when === "remove") throw new UserError("To remove a shutdown use /removeshutdown.");
      if (when !== "now" && !/^\d{4}-\d{2}-\d{2}$/.test(when)) {
        throw new UserError("`date` must be YYYY-MM-DD or `now` (already shut down).");
      }
      const head = [`!shutdown ${appIdOf(values.appid)} ${when}`];
      if (clean(values.scope)) head.push(quoteOpt("scope", clean(values.scope)));
      if (values.achievements !== undefined) {
        head.push(`achievements=${targetsOf(values.achievements, "achievements", { allowNone: true })}`);
      }
      return [head.join(" "), ...textLines(values)].join("\n");
    }
    case "removeshutdown":
      return `!removeshutdown ${appIdOf(values.appid)}`;
    case "cleartags":
      return `!cleartags ${appIdOf(values.appid)} apiname=${targetsOf(values.api_name, "api_name")}`;
    case "remove": {
      const app = appIdOf(values.appid);
      return clean(values.api_name) ? `!remove ${app} apiname=${targetsOf(values.api_name, "api_name")}` : `!remove ${app}`;
    }
    case "depot": {
      const ref = depotRefOf(values.appid, values.depot_id, values.manifest);
      const head = `!depot ${ref.app} ${ref.depot}`;
      if (values.remove === true) return `${head} remove`;
      // Padrão: acrescenta à depot. `action:unlink` tira só essas; `action:replace` troca a lista.
      const action = ["unlink", "replace"].includes(clean(values.action)) ? ` ${clean(values.action)}` : "";
      const out = [head + action, `apiname=${targetsOf(values.api_name, "api_name")}`];
      if (ref.manifest) out.push(`manifest=${ref.manifest}`);
      if (clean(values.label)) out.push(quoteOpt("label", clean(values.label).replace(/\|/g, "/").slice(0, 60)));
      if (clean(values.branch)) out.push(quoteOpt("branch", clean(values.branch).replace(/\|/g, "/").slice(0, 40)));
      return out.join(" ");
    }
    case "apply":
      return applyTextOf(values.command);
    case "set":
      return setTextOf(sub, values);
    case "badge":
      return badgeTextOf(sub, values, resolved);
    case "allowflagger":
    case "removeflagger":
      return `!${name} ${steamId64Of(values.steam_id)}`;
    case "tag": {
      const key = clean(values.key).toLowerCase();
      if (BUILTIN_TAGS.includes(key)) throw new UserError(`\`${key}\` is a built-in tag: its name is already translated in the app.`);
      if (NOT_TAGS.includes(key)) throw new UserError(`\`${key}\` is not a tag.`);
      if (!TAG_KEY.test(key)) throw new UserError("Tag keys use lowercase letters, numbers and `_` (2–32 chars), starting with a letter. Ex.: `grindy`.");
      if (sub === "remove") return `!tag remove ${key}`;
      return [`!tag add ${key}`, ...textLines(values)].join("\n");
    }
    default:
      throw new UserError(`Unknown command /${name}.`);
  }
}

const HELP = [
  "**Achievement Helper — warnings**",
  "Targets: one API name, several with `;` or `all`.",
  "`/ach` mark achievements: `obtainability` (unobtainable · possibly_obtainable · broken_but_obtainable · none), `add_tags` / `remove_tags`, `date` + `frequency` (date_sensitive: the day it unlocks; once · yearly), `dlc_app_id` (dlc_required), note",
  "`/shutdown` servers shutting down on a date (`YYYY-MM-DD`) or already off (`now`); `achievements`: none · all · `ACH_1;ACH_2` · `/removeshutdown` takes it off",
  "`/remove` a game or achievements · `/show` what's published · `/tag add|remove|list` names for your tags",
  "`/depot` add achievements to a depot (paste the `download_depot …` line in `depot_id`) · `action:unlink` · `remove:true`",
  "`/apply command:` paste a text command (`!ach …`, `!shutdown …`, e.g. from the app's Flag mode).",
  "`/allowflagger` · `/removeflagger` · `/listflaggers`: Steam accounts (SteamID64) that see the app's flagging mode (it only builds commands).",
  "`/set create|edit|addgames|removegames|refresh|delete|list|show`: Official Sets, numbered in creation order. Fields: `tag` (franchise · developer · others), `apps` (AppIDs), names/descriptions en/pt/es, `cover` (AppID; `none` = random), `color`, `order`. `edit` changes only what you pass; `refresh` re-reads Steam.",
  "`/badge create|edit|give|remove|delete|list|show`: Profile badges, numbered in creation order. `create`: `name_en` (+ pt/es, descriptions) and the `image` attached (png · webp · jpg · gif, 256 KB max). `give` / `remove`: badge `id` + player `steam_id`.",
  `Built-in tags: ${BUILTIN_TAGS.join(", ")} (new keys work too)`,
  "Notified: obtainability → players without that achievement · `none` / removing a mark or shutdown → the same players (can unlock now) · `date` → players without it, that day · shutdown → players below 100% · tags → nobody.",
  "Changes are published in about 1 minute (✅ on the message, or ❌ with the reason); the app picks them up within ~15 seconds after that.",
].join("\n");

/** "id1, id2\r\n" → ["id1", "id2"]: o secret pode vir com espaço/quebra de linha do terminal. */
export const idList = (v) => String(v ?? "").split(/[\s,;]+/).filter(Boolean);

export function isAdmin(interaction, env) {
  const user = interaction.member?.user?.id ?? interaction.user?.id;
  if (user && idList(env.ADMIN_USER_IDS).includes(user)) return true;
  const roles = interaction.member?.roles ?? [];
  return idList(env.ADMIN_ROLE_ID).some((r) => roles.includes(r));
}

/** Dispara o workflow de sync (workflow_dispatch). Espera um pouco para a resposta já estar no canal. */
export async function triggerSync(env, delayMs = 3000) {
  if (!env.GITHUB_DISPATCH_TOKEN || !env.GITHUB_REPO) return false;
  if (delayMs) await new Promise((r) => setTimeout(r, delayMs));
  const res = await fetch(`https://api.github.com/repos/${env.GITHUB_REPO}/actions/workflows/discord-warnings-sync.yml/dispatches`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${env.GITHUB_DISPATCH_TOKEN}`,
      Accept: "application/vnd.github+json",
      "User-Agent": "achievement-warnings-bot",
      "X-GitHub-Api-Version": "2022-11-28",
    },
    body: JSON.stringify({ ref: "main" }),
  });
  if (!res.ok) console.log(`sync dispatch failed: HTTP ${res.status}`);
  return res.ok;
}

async function handleCommand(interaction, env, ctx) {
  const { name } = interaction.data;
  const { sub, values } = optionsOf(interaction.data);
  if (name === "help") return reply(HELP);
  if (!isAdmin(interaction, env)) return reply("⛔ Only admins can use this command.");

  const feed = await loadFeed(env.FEED_URL);
  if (name === "show") {
    const appId = appIdOf(values.appid);
    const game = feed.games?.[appId];
    if (!game) return reply(`No warning published for \`${appId}\` (changes from the last ~10 min may not be published yet).`);
    const text = JSON.stringify(game, null, 2);
    return reply("```json\n" + (text.length > 1900 ? text.slice(0, 1880) + "\n…" : text) + "\n```");
  }
  if (name === "listflaggers") {
    const list = Array.isArray(feed.allowed_flaggers) ? feed.allowed_flaggers : [];
    if (!list.length) return reply("No SteamID64 is allowed to flag achievements in the app yet. Use `/allowflagger`.");
    return reply(`**Allowed flaggers** (${list.length})\n` + list.map((s) => `\`${s}\``).join("\n"));
  }
  if (name === "set" && (sub === "list" || sub === "show")) return reply(setInfo(sub, values, feed));
  if (name === "badge" && (sub === "list" || sub === "show")) return reply(badgeInfo(sub, values, feed));
  if (name === "tag" && sub === "list") {
    const tags = feed.tags ?? {};
    const lines = [...BUILTIN_TAGS.map((k) => `\`${k}\` (built-in)`)];
    for (const k of Object.keys(tags).sort()) {
      if (BUILTIN_TAGS.includes(k)) continue;
      const t = tags[k];
      lines.push(`\`${k}\` — ${t.label_en || k} / ${t.label_pt || "—"}`);
    }
    return reply("**Tags** (never notify)\n" + lines.join("\n"));
  }

  // O sync só lê o canal de admins: confirmação em outro canal nunca seria aplicada.
  if (env.ADMIN_CHANNEL_ID && interaction.channel_id !== env.ADMIN_CHANNEL_ID) {
    return reply(`⚠️ Use this command in <#${env.ADMIN_CHANNEL_ID}> so it can be published.`);
  }
  const command = toTextCommand(name, sub, values, feed, interaction.data.resolved);
  const user = interaction.member?.user?.id ?? interaction.user?.id;
  // Visível no canal (não efêmera): é esta mensagem que o sync aplica.
  const instant = Boolean(env.GITHUB_DISPATCH_TOKEN && env.GITHUB_REPO);
  if (instant) ctx?.waitUntil(triggerSync(env));
  const when = instant ? "published in about 1 minute" : "published on the next sync (~10 min)";
  return reply(`✅ **Queued** by <@${user}> — ${when}.\n\`\`\`text\n${command}\n\`\`\``, false);
}

async function handleAutocomplete(interaction, env) {
  const focused = (interaction.data.options ?? []).flatMap((o) => (o.type === 1 ? o.options ?? [] : [o])).find((o) => o.focused);
  // Listas separadas por vírgula: completa só o último item.
  const typed = String(focused?.value ?? "");
  const parts = typed.split(",");
  const last = parts.pop().trim().toLowerCase();
  const prefix = parts.map((p) => p.trim()).filter(Boolean);
  const feed = await loadFeed(env.FEED_URL);
  const choices = allTags(feed)
    .filter((t) => t.includes(last) && !prefix.includes(t))
    .slice(0, 25)
    .map((t) => {
      const value = [...prefix, t].join(",");
      const label = feed.tags?.[t]?.label_en ? `${value} — ${feed.tags[t].label_en}` : value;
      return { name: label.slice(0, 100), value: value.slice(0, 100) };
    });
  return json({ type: AUTOCOMPLETE_RESULT, data: { choices } });
}

export default {
  async fetch(request, env, ctx) {
    if (request.method !== "POST") return new Response("Achievement Helper warnings bot", { status: 200 });
    const body = await request.text();
    if (!(await verify(request, body, env.DISCORD_PUBLIC_KEY))) return new Response("invalid request signature", { status: 401 });

    const interaction = JSON.parse(body);
    try {
      if (interaction.type === PING) return json({ type: PONG });
      if (interaction.type === COMMAND) return await handleCommand(interaction, env, ctx);
      if (interaction.type === AUTOCOMPLETE) return await handleAutocomplete(interaction, env);
      return reply("Unsupported interaction.");
    } catch (e) {
      if (e instanceof UserError) return reply(`❌ ${e.message}`);
      return reply("❌ Something went wrong. Try again in a moment.");
    }
  },
};
