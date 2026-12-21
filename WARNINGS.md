# Warnings feed (broken / unobtainable achievements)

`unobtainable_warnings.json` is read by the Achievement Tracker app on its own: when it opens and
then every 15 seconds (it only downloads the file when it changed). It is edited **only by admins**, from the `#admins-flag`
channel on Discord (or by hand on GitHub).

## What you can mark

| What | Where | Who gets notified |
|---|---|---|
| **Obtainability**: `unobtainable`, `possibly_obtainable`, `broken_but_obtainable` | achievements | players who started the game and **don't have that achievement** |
| **Shutdown** with a date | the game (its own block) | players who started the game and **aren't at 100%** |
| **Tags**: `mp_required`, `dlc_required`, `unavailable` (yet to be released), `developer_required`, `date_sensitive`, or any new key | achievements | **nobody** (they're just labels and a filter) |

**Achievement targets.** Wherever you name achievements, you can give one API name, several
separated by `;` (`ACH_ONLINE_WIN;ACH_ONLINE_RANKED`), or `all` for every achievement of the
game. Only `;` separates names: a name can have spaces inside it (`Pedro Approbato;Outra Conquista`).
Spaces around `;` and repeated names are ignored.

- Any achievement with an obtainability automatically flags the game as having broken
  achievements. You don't set a game status for it.
- **Shutdown** before the date shows as a *Shutdown warning*. On or after the date, it shows as
  *Shut down*. With no date (`now`), the game is already shut down. Which achievements break on
  that date depends on `achievements`:
  - `none` (default): only the game is flagged, no achievement breaks;
  - `ACH_1;ACH_2`: only those achievements break;
  - `all`: every achievement of the game breaks.
- `shutdown` is **not a tag**. It only exists as the game's shutdown block.
- Removing a shutdown (`/removeshutdown`) puts back the achievements that were broken only by it.
- Players with 0 achievements get the heads-up when they open the game (before their first
  achievement counts toward their Steam average). Tags never trigger it.
- Each item notifies once per player.

## How it works

1. An admin uses a slash command in `#admins-flag`. The bot answers **right away**
   (Cloudflare Worker in `discord-worker/`) with the change it understood.
2. The Worker starts the sync (`.github/workflows/discord-warnings-sync.yml`) right away, so
   the change is in the feed in about 1 minute. The message gets ✅, or ❌ with the reason.
   Without the `GITHUB_DISPATCH_TOKEN` secret, it waits for the GitHub schedule (every ~10 min,
   but GitHub may delay or skip scheduled runs for hours).
3. The app picks up the new feed within about 15 seconds. There is no manual sync button.

## Slash commands

| Command | What it does |
|---|---|
| `/ach appid api_name [obtainability] [add_tags] [remove_tags] [en] [pt]` | Mark achievements (`api_name`: one, `ACH_1;ACH_2` or `all`). `obtainability: None` clears it, and the app tells players who started the game and don't have it that they can unlock it now. An achievement left with nothing is removed |
| `/shutdown appid date [scope] [achievements] [en] [pt]` | Add or change the shutdown. `date` = `YYYY-MM-DD` or `now` (already off). `achievements` = `none`, `all` or `ACH_1;ACH_2`. `en`/`pt` = shutdown summary |
| `/removeshutdown appid` | Remove the game's shutdown |
| `/remove appid [api_name]` | Remove a game's warning, or some achievements (`ACH_1;ACH_2`, or `all` for the all-achievements mark) |
| `/show appid` | Show what is published (only you see it) |
| `/tag add key [en] [pt]` · `/tag remove key` · `/tag list` | Names for your own tags |
| `/set create` · `edit` · `addgames` · `removegames` · `delete` · `list` · `show` | Official Sets in the app (see below) |
| `/badge create` · `edit` · `give` · `remove` · `delete` · `list` · `show` | Profile badges (see below) |
| `/help` | How it works |

Tag options suggest the built-in tags and the ones already used as you type. A new key (for
example `needs_coop`) is created on its first use, with a name made from the key. Rename it with
`/tag add`.

The app writes the game's summary from what's marked (in English or Portuguese), so there is no
command for it. To flag every achievement of a game, use `/ach api_name:all` (`/game` was removed).

### Examples

```
/ach appid:366260 api_name:MS2_015 obtainability:Unobtainable en:Doesn't unlock since patch 1.2
/ach appid:620 api_name:COOP_WIN add_tags:mp_required,date_sensitive
/ach appid:219150 api_name:ACH_ONLINE_WIN;ACH_ONLINE_RANKED obtainability:Unobtainable
/ach appid:219150 api_name:all add_tags:mp_required en:All achievements require online connection.
/shutdown appid:1063730 date:2027-01-31 scope:Entire game achievements:all
/shutdown appid:219150 date:now achievements:ACH_ONLINE_WIN;ACH_ONLINE_RANKED
/removeshutdown appid:219150
```

## Text commands (still work)

Named parameters run until the next parameter, a `|` or the end of the line, so API names with
spaces work there too:

```
!setwarning 219150 apiname=Pedro Approbato ; Segunda Conquista tags=[mp_required] obtainability=unobtainable
!setshutdown 219150 date=2026-12-31 shutdown_ach=Pedro Approbato;Outra Conquista | en="Servers close" | pt="Servidores fecham"
```

`!setwarning` = `!ach`, `!setshutdown` = `!shutdown`, `shutdown_ach=` = `achievements=`.

Date-sensitive achievement: `!ach 219150 apiname=Xmas Event date=2026-12-25` (or `date` in /ach) stores the day
it can be unlocked and adds the `date_sensitive` tag. On that day, players who have the game and don't have the
achievement are notified (once). `date=none` removes the date.
Add `frequency=yearly` (or `frequency: Yearly` in /ach) for events that come back every year on the same day:
the app then notifies again each year. `frequency=once` (the default) is a single date.

DLC-required achievement: `!ach 219150 apiname=Pedro Approbato;Conquista DLC 1 dlc_app_id=456780`
(or `dlc_app_id` in /ach) stores which DLC the achievements need and adds the `dlc_required` tag. It works for one
achievement, several with `;` or `all`. The bot asks Steam for the DLC's official name and only saves it if Steam
confirms the AppID is a DLC **of that game**; otherwise it replies with the problem and changes nothing (also when Steam
can't be reached). Nobody types the name. The app shows it with a link to the DLC's Steam store page. Like every tag, it
never notifies. `dlc_app_id=none` removes the DLC (the tag stays; `del=dlc_required` removes everything).

Clear tags: `!cleartags 219150 apiname=Pedro Approbato;ACH_2` (or `/cleartags`, or `all`) removes every tag from
those achievements, together with the date (`date_sensitive`) and the DLC (`dlc_required`) that depended on them.
Obtainability and note stay; an achievement left with nothing is removed from the warning. Tags never notify, so this
doesn't notify either.

Achievement obtainable again: `!clearwarning 219150 apiname=Pedro Approbato;ACH_2` (same as `obtainability=none`).
It clears the obtainability (tags and note stay) and bumps the revision; players who started the game
and don't have the achievement are told they can unlock it now. Removing the mark, the game or the
shutdown does the same. Changing to another category (e.g. unobtainable → broken_but_obtainable) doesn't notify this.


`!ach`, `!shutdown`, `!removeshutdown`, `!remove`, `!show`, `!tag add|remove`, `!tags`, `!help`. They're
the same as the slash commands, with `en:` / `pt:` on their own lines (`!help` shows the
syntax). They're applied on the next sync, with no instant reply. Old forms still work, such as
`!ach <appid> <API> unobtainable_100|partial_broken|servers_shutdown|<tag>`, `!ach … shutdown=yes`
(adds the achievements to the shutdown list), `!ach … tags=a,b` (replaces all tags), `!shutdown <appid> remove`
and `!game <appid> obtainability=…` / `!game <appid> servers_shutdown shutdown=YYYY-MM-DD`.

## /apply (paste a text command)

Discord only gives the bot the text of normal messages when the bot has the "Message Content Intent", so
`!` commands typed in the channel may be ignored. `/apply command:` takes the same text (for example the
command built by the app's Flag mode) and publishes it like any slash command. Notes go on the same line:
`!ach 220 apiname=ACH_1 obtainability=unobtainable | en="Broken since patch 2" | pt="Quebrada desde o patch 2"`.

## Official Sets

The Sets tab shows the Official Sets published here, filtered by tag: **Franchise**, **Developer** or **Others**.

- `/set create id:souls-like tag:Franchise apps:374320, 570940 name_en:Dark Souls [name_pt] [name_es] [desc_en] [desc_pt] [desc_es] [color] [order]`
- `/set edit id:souls-like …` changes only what you fill in (`apps` replaces the whole list)
- `/set addgames id:… apps:…` · `/set removegames id:… apps:…` · `/set delete id:…`
- `/set list` · `/set show id:…` (read-only, any channel)

Text form (also through `/apply`): `!set create souls-like tag=franchise apps=374320,570940 name_en="Dark Souls" desc_en="You will die."`.
The `id` uses lowercase letters, numbers and `-`. Names and descriptions fall back to English when a language
is missing. Until the first `/set` change, the app shows the Official Sets it ships with; that first change
copies them into the feed, so they can be edited or deleted like any other.

## Profile badges

Badges show in the header of the player's Profile in the app. Only admins create them and give them to
Steam accounts (there is no way to earn one in the app).

- `/badge create name_en:Beta Tester image:<attach a file> [name_pt] [name_es] [desc_en] [desc_pt] [desc_es] [order]`
  creates a badge. The bot numbers badges in creation order (`/badge list` shows the numbers). The image is
  a normal Discord attachment: **png, webp, jpg or gif, up to 256 KB** (the app shows it small, so a square
  64–128 px image is plenty).
- `/badge give id:1 steam_id:76561198000000000` · `/badge remove id:1 steam_id:…` (SteamID64 of the account)
- `/badge edit id:1 …` changes only what you fill in; a new `image` replaces the old one
- `/badge delete id:1` deletes the badge and takes it from every player
- `/badge list` · `/badge show id:1` (read-only, any channel)

Text form (also through `/apply`; `/apply` can't carry an image, so create badges with the slash command):
`!badge give 1 steam_id=76561198000000000`.

How it is published: the Worker checks the attachment (type, size, Discord CDN link) and queues
`!badge create … image_url=…`; the sync downloads the image, checks its real content (not just the name),
saves it as `badges/badge-<n>-<hash>.<ext>` in this repository and adds the badge to the `badges` block of
`unobtainable_warnings.json`:

```json
"badges": { "1": { "name_en": "Beta Tester", "name_pt": "", "name_es": "", "description_en": "", "description_pt": "",
  "description_es": "", "image": "badge-1-1a2b3c4d.png", "order": 1, "steam_ids": ["76561198000000000"] } }
```

The app builds the image address from `image` (a plain file name, never a path or URL):
`https://raw.githubusercontent.com/pedrooapp/achievement-tracker-releases/main/badges/<image>`. A new image
gets a new file name, so the old picture never lingers in caches; the old file is deleted.

## Depots linked to achievements (admins only)

When an achievement needs a specific build (for example an older version where it still unlocks), admins link
the Steam depot to it. Players see `Depot #id` on the achievement, with "Copy number", "Copy console command"
(`download_depot <appid> <depot> <manifest>`, which they paste into Steam themselves), "Open in Steam" / "Install game" and
"Open Steam console". The app never downloads or installs anything; Steam decides ownership and eligibility.

- `/depot appid:1158940 depot_id:download_depot 1158940 1158941 88109428883594882 api_name:ACH_1;ACH_2 label:Legacy build`
  (paste the whole `download_depot` line from SteamDB into `depot_id`, or give `depot_id` and `manifest` apart)
- `!depot download_depot 1158940 1158941 88109428883594882 apiname=ACH_1;ACH_2 label="Legacy build" branch=legacy`
  or `!depot 1158940 1158941 apiname=ACH_1;ACH_2 manifest=88109428883594882` (also from the app's Flag mode)
- `/depot appid:367520 depot_id:367521 remove:true` or `!depot 367520 367521 remove`

A game can have several depots, and an achievement can be in more than one. `!depot` **adds** the achievements to
the depot (the ones already linked stay). `!depot <appid> <depot> unlink <targets>` (or `/depot … action:unlink`) takes
only those off; `replace` swaps the whole list; `remove` takes the depot off the game. `label`, `branch` and `manifest` stay when not given
(`manifest=none` removes it). The app's console command is `download_depot <appid> <depot> <manifest>`. In the feed:
`games.<appid>.depots.<depot_id> = {"label": "…", "branch": "…", "manifest": "88109428883594882", "achievements": ["ACH_1"]}`
(`manifest` is text: it doesn't fit a JavaScript number).

## In-app flagging mode (allowed flaggers)

Admins choose which Steam accounts see the flagging mode in the app's game details (select achievements by
clicking them, pick obtainability / tags / DLC, and copy the ready `!ach` command):

- `/allowflagger steam_id:76561198000000000` or `!allowflagger 76561198000000000`
- `/removeflagger steam_id:…` or `!removeflagger …`
- `/listflaggers` or `!listflaggers`

The SteamID64 must have 17 digits and start with `7656119`. The list is saved in the feed as `allowed_flaggers`
(a public file: it only says which accounts see the mode). The app compares it with the Steam account in use. The
mode never publishes anything by itself: the copied command still has to be posted in the admin channel by
someone with the admin role.

## Feed format (version 3)

```json
{
  "version": 3,
  "games": {
    "219150": {
      "revision": 3,
      "summary_en": "", "summary_pt": "",
      "shutdown_info": {
        "is_shutdown": true,
        "shutdown_date": "2024-06-30",
        "scope": "Online mode",
        "achievement_scope": "specific",
        "target_achievements": ["ACH_ONLINE_WIN", "ACH_ONLINE_RANKED"],
        "summary_en": "Official multiplayer servers shut down.",
        "summary_pt": "Servidores multiplayer oficiais encerrados."
      },
      "all_achievements": { "obtainability": null, "tags": ["mp_required"], "note_en": "All achievements require online connection.", "note_pt": "" },
      "achievements": {
        "ACH_ONLINE_WIN": { "obtainability": "unobtainable", "tags": ["mp_required", "date_sensitive"], "note_en": "", "note_pt": "" }
      }
    }
  },
  "tags": { "needs_coop": { "label_en": "Needs coop", "label_pt": "" } },
  "official_sets": {
    "valve-classics": {
      "tag": "developer", "color": "orange", "order": 1, "app_ids": [400, 620, 220, 550],
      "name_en": "Valve Classics", "name_pt": "Clássicos da Valve", "name_es": "Clásicos de Valve",
      "description_en": "…", "description_pt": "…", "description_es": "…"
    }
  }
}
```

`achievement_scope` is `none`, `specific` (uses `target_achievements`) or `all`. The sync also
writes the fields of the older formats (v2: `shutdown`, the game's `obtainability`, achievement
`shutdown`; v1: `status`, each achievement's `type`), so older versions of the app keep working.
Feeds on version 1 or 2 are migrated automatically on the next sync.

## Setup reference

- **GitHub** (this repo → Settings → Secrets and variables → Actions): secret `DISCORD_BOT_TOKEN`;
  variables `DISCORD_CHANNEL_ID`, `DISCORD_ADMIN_ROLE_ID`, `DISCORD_APPLICATION_ID`, `DISCORD_GUILD_ID`.
- **Cloudflare Worker** (`discord-worker/`): `npx wrangler deploy`. Instant sync: create a
  fine-grained GitHub token for this repository only, with **Actions: Read and write**, then run
  `npx wrangler secret put GITHUB_DISPATCH_TOKEN` in `discord-worker/` and paste it. Settings live in
  `wrangler.toml` (no secrets: only Discord's *public* key).
- **Admins** (who can flag): everyone with the Discord role `1574927607231815760`. Give or take the role in
  Discord (Server Settings → Members) and it applies right away: no IDs to configure. The role
  lives in the GitHub variable `DISCORD_ADMIN_ROLE_ID` and in the Worker secret `ADMIN_ROLE_ID`;
  to switch to another role run `tools/discord-admins.ps1 -Role <role id>` in the app repo.
- **Discord Developer Portal** → General Information → *Interactions Endpoint URL* = the
  Worker URL. Message Content Intent must stay on (for text commands).
- **Slash commands**: after changing `discord-worker/commands.json`, run
  Actions → "Register Discord commands".
