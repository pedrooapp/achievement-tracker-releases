"""Testes do sync de avisos pelo Discord (sem rede: o Discord é simulado).

Rodar:  python -m unittest scripts/test_discord_warnings_sync.py
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import discord_warnings_sync as sync  # noqa: E402


REAL_FETCH = sync._fetch_badge_image


def run(feed, text, now=1):
    return sync.apply_command(feed, sync.parse_command(text), now)


class Parse(unittest.TestCase):
    def test_parse_with_texts_and_options(self):
        cmd = sync.parse_command('!shutdown 219150 2024-06-30 scope="online mode" achievements=A;B\nen: Servers off.\npt: Servidores desligados.')
        self.assertEqual((cmd.name, cmd.args), ("shutdown", ["219150", "2024-06-30"]))
        self.assertEqual(cmd.options, {"scope": "online mode", "achievements": "A;B"})
        self.assertEqual((cmd.en, cmd.pt), ("Servers off.", "Servidores desligados."))
        self.assertIsNone(sync.parse_command("just chatting about the game"))

    def test_split_targets(self):
        self.assertEqual(sync.split_targets(" ACH_1 ; ACH_2 ; ACH_1 "), ["ACH_1", "ACH_2"])
        self.assertEqual(sync.split_targets(";;"), [])


class SpacesInApiNames(unittest.TestCase):
    """API names podem ter espaços internos; só `;` separa conquistas."""

    def test_setwarning_single_name_with_spaces(self):
        feed = {"games": {}}
        run(feed, "!setwarning 219150 apiname=Pedro Approbato obtainability=unobtainable")
        a = feed["games"]["219150"]["achievements"]
        self.assertEqual(list(a), ["Pedro Approbato"])
        self.assertEqual(a["Pedro Approbato"]["obtainability"], "unobtainable")

    def test_setwarning_many_names_with_spaces_and_tag_brackets(self):
        feed = {"games": {}}
        run(feed, "!setwarning 219150 apiname=Pedro Approbato ; Segunda Conquista Com Espaco tags=[mp_required]")
        a = feed["games"]["219150"]["achievements"]
        self.assertEqual(sorted(a), ["Pedro Approbato", "Segunda Conquista Com Espaco"])
        self.assertTrue(all(x["tags"] == ["mp_required"] for x in a.values()))

    def test_setshutdown_with_pipes_and_spaces(self):
        feed = {"games": {}}
        run(feed, '!setshutdown 219150 date=2026-12-31 shutdown_ach=Pedro Approbato;Outra Conquista | en="Servers close | soon" | pt="Servidores fecham"')
        info = feed["games"]["219150"]["shutdown_info"]
        self.assertEqual((info["shutdown_date"], info["achievement_scope"]), ("2026-12-31", "specific"))
        self.assertEqual(info["target_achievements"], ["Pedro Approbato", "Outra Conquista"])
        self.assertEqual((info["summary_en"], info["summary_pt"]), ("Servers close | soon", "Servidores fecham"), "| entre aspas fica no texto")

    def test_worker_format_and_remove(self):
        feed = {"games": {}}
        run(feed, "!ach 5 apiname=A B;C obtainability=possibly_obtainable add=mp_required\nen: Note.")
        a = feed["games"]["5"]["achievements"]
        self.assertEqual((sorted(a), a["A B"]["note_en"], a["C"]["tags"]), (["A B", "C"], "Note.", ["mp_required"]))
        run(feed, "!remove 5 apiname=A B")
        self.assertEqual(list(feed["games"]["5"]["achievements"]), ["C"])
        run(feed, "!shutdown 5 now achievements=Ranked Win ; C")
        self.assertEqual(feed["games"]["5"]["shutdown_info"]["target_achievements"], ["Ranked Win", "C"])

    def test_only_semicolon_separates(self):
        self.assertEqual(sync.split_targets(" Pedro Approbato ; Outra , Com Vírgula ;Pedro Approbato "), ["Pedro Approbato", "Outra , Com Vírgula"])
        with self.assertRaises(sync.CommandError):
            run({"games": {}}, "!ach 5 apiname=Bad=Name unobtainable")


class Depots(unittest.TestCase):
    def test_link_update_and_remove(self):
        feed = {"games": {}}
        run(feed, '!depot 367520 12345 apiname=Pedro Approbato;ACH_2 label="Legacy   build" branch=legacy')
        d = feed["games"]["367520"]["depots"]["12345"]
        self.assertEqual(d, {"label": "Legacy build", "branch": "legacy", "achievements": ["Pedro Approbato", "ACH_2"]})
        # Marcar outra conquista depois ACRESCENTA (as antigas continuam); label/branch ficam.
        run(feed, "!depot 367520 012345 ACH_3")
        d = feed["games"]["367520"]["depots"]["12345"]
        self.assertEqual((d["achievements"], d["label"], d["branch"]), (["Pedro Approbato", "ACH_2", "ACH_3"], "Legacy build", "legacy"))
        run(feed, "!depot 367520 12345 apiname=ACH_2")  # repetida: não duplica
        self.assertEqual(feed["games"]["367520"]["depots"]["12345"]["achievements"], ["Pedro Approbato", "ACH_2", "ACH_3"])
        run(feed, "!depot 367520 999 ACH_1")
        self.assertEqual(list(feed["games"]["367520"]["depots"]), ["999", "12345"])
        run(feed, "!depot 367520 999 remove")
        run(feed, "!depot 367520 12345 remove")
        # Jogo só com depots: some quando a última sai (e não some enquanto houver depot).
        self.assertNotIn("367520", feed["games"])

    def test_several_depots_and_unlink_replace(self):
        feed = {"games": {}}
        run(feed, "!depot 620 5 ACH_1;ACH_2")
        run(feed, "!depot 620 7 ACH_2;ACH_3")  # outra depot do mesmo jogo; ACH_2 fica nas duas
        deps = feed["games"]["620"]["depots"]
        self.assertEqual((deps["5"]["achievements"], deps["7"]["achievements"]), (["ACH_1", "ACH_2"], ["ACH_2", "ACH_3"]))
        run(feed, "!depot 620 5 unlink apiname=ACH_1")
        self.assertEqual(feed["games"]["620"]["depots"]["5"]["achievements"], ["ACH_2"])
        self.assertEqual(feed["games"]["620"]["depots"]["7"]["achievements"], ["ACH_2", "ACH_3"])
        run(feed, "!depot 620 7 replace ACH_9")
        self.assertEqual(feed["games"]["620"]["depots"]["7"]["achievements"], ["ACH_9"])
        run(feed, "!depot 620 5 unlink ACH_2")  # última conquista sai: a depot sai
        self.assertEqual(list(feed["games"]["620"]["depots"]), ["7"])
        for bad in ("!depot 620 7 unlink", "!depot 620 8 unlink ACH_1", "!depot 620 7 remove ACH_1", "!depot 620 7 unlink replace ACH_1"):
            with self.assertRaises(sync.CommandError, msg=bad):
                run(feed, bad)

    def test_game_with_only_depots_is_kept(self):
        feed = {"games": {}}
        run(feed, "!depot 620 5 ACH_1")
        run(feed, "!help")
        self.assertIn("620", feed["games"])
        self.assertFalse(sync.is_empty_game(feed["games"]["620"]))

    def test_invalid(self):
        feed = {"games": {}}
        for bad in ("!depot 620 0 ACH_1", "!depot 620 abc ACH_1", "!depot 620 99999999999 ACH_1", "!depot 620 5 all", "!depot 620 5", "!depot 620 5 remove"):
            with self.assertRaises(sync.CommandError, msg=bad):
                run(feed, bad)
        self.assertEqual(feed["games"], {})

    def test_help_mentions_depot(self):
        self.assertIn("!depot", sync.HELP)

    def test_pasted_console_line_keeps_manifest(self):
        feed = {"games": {}}
        sync.apply_command(feed, sync.parse_command("!depot download_depot 1158940 1158941 88109428883594882 ACH_1;ACH_2 label=Old"), 1)
        d = feed["games"]["1158940"]["depots"]["1158941"]
        self.assertEqual(d["manifest"], "88109428883594882")
        self.assertEqual(d["achievements"], ["ACH_1", "ACH_2"])
        # Atualizar sem manifest mantém o anterior; manifest=none tira.
        sync.apply_command(feed, sync.parse_command("!depot 1158940 1158941 apiname=ACH_3"), 2)
        self.assertEqual(feed["games"]["1158940"]["depots"]["1158941"]["manifest"], "88109428883594882")
        sync.apply_command(feed, sync.parse_command("!depot 1158940 1158941 apiname=ACH_3 manifest=none"), 3)
        self.assertNotIn("manifest", feed["games"]["1158940"]["depots"]["1158941"])
        sync.apply_command(feed, sync.parse_command("!depot download_depot 1158940 1158941 88109428883594882 remove"), 4)
        self.assertNotIn("1158940", feed["games"])

    def test_bad_manifest(self):
        with self.assertRaises(sync.CommandError):
            sync.apply_command({"games": {}}, sync.parse_command("!depot 1158940 1158941 ACH_1 manifest=12a"), 1)
        with self.assertRaises(sync.CommandError):
            sync.apply_command({"games": {}}, sync.parse_command("!depot 1158940 1158941 ACH_1 manifest=99999999999999999999"), 1)


class Obtainability(unittest.TestCase):
    def test_ach_obtainability_and_tags(self):
        feed = {"games": {}}
        run(feed, "!ach 10 BOSS unobtainable tags=mp_required,date_sensitive\nen: Event is over.", 100)
        game = feed["games"]["10"]
        ach = game["achievements"]["BOSS"]
        self.assertEqual((ach["obtainability"], ach["tags"], ach["note_en"]), ("unobtainable", ["mp_required", "date_sensitive"], "Event is over."))
        self.assertEqual((game["revision"], feed["version"], feed["updated_at"]), (1, 3, 100))
        # Campos antigos para versões antigas do app.
        self.assertEqual((ach["type"], game["status"]), ("unobtainable_100", "unobtainable_100"))

        run(feed, "!ach 10 BOSS possibly_obtainable add=unavailable del=date_sensitive", 200)
        ach = feed["games"]["10"]["achievements"]["BOSS"]
        self.assertEqual((ach["obtainability"], ach["tags"], ach["type"]), ("possibly_obtainable", ["mp_required", "unavailable"], "partial_broken"))

        # Tira a obtenção: só sobram as tags (nunca notificam).
        run(feed, "!ach 10 BOSS none", 300)
        ach = feed["games"]["10"]["achievements"]["BOSS"]
        self.assertNotIn("obtainability", ach)
        self.assertEqual((ach["type"], feed["games"]["10"]["status"], feed["games"]["10"]["revision"]), ("mp_required", "mp_required", 3))

    def test_semicolon_list_applies_to_each(self):
        feed = {"games": {}}
        run(feed, "!ach 10 A ; B;A unobtainable")
        run(feed, "!ach 10 B;C add=mp_required")
        a = feed["games"]["10"]["achievements"]
        self.assertEqual(sorted(a), ["A", "B", "C"])
        self.assertEqual((a["A"]["obtainability"], a["B"]["obtainability"], a["C"].get("obtainability")), ("unobtainable", "unobtainable", None))
        self.assertEqual((a["A"]["tags"], a["B"]["tags"], a["C"]["tags"]), ([], ["mp_required"], ["mp_required"]))
        run(feed, "!remove 10 A;C")
        self.assertEqual(sorted(feed["games"]["10"]["achievements"]), ["B"])

    def test_all_target(self):
        feed = {"games": {}}
        run(feed, "!ach 10 all broken_but_obtainable add=mp_required\nen: Everything needs online.")
        game = feed["games"]["10"]
        self.assertEqual(game["all_achievements"], {"obtainability": "broken_but_obtainable", "tags": ["mp_required"], "note_en": "Everything needs online.", "note_pt": ""})
        self.assertEqual((game["obtainability"], game["status"]), ("broken_but_obtainable", "partial_broken"), "v2/v1 para apps antigos")
        run(feed, "!game 10 obtainability=unobtainable")
        self.assertEqual(feed["games"]["10"]["all_achievements"]["obtainability"], "unobtainable", "!game obtainability = alvo all")
        run(feed, "!remove 10 all")
        self.assertNotIn("10", feed["games"], "sem mais nada marcado, o jogo sai do feed")

    def test_new_tags_are_created_on_the_fly(self):
        feed = {"games": {}}
        run(feed, "!ach 10 X add=needs-coop,mp_required")
        self.assertEqual(feed["games"]["10"]["achievements"]["X"]["tags"], ["needs_coop", "mp_required"])
        self.assertEqual(feed["tags"]["needs_coop"]["label_en"], "Needs coop")
        self.assertNotIn("mp_required", feed["tags"], "oficiais não precisam de nome")

    def test_empty_achievement_is_removed(self):
        feed = {"games": {}}
        run(feed, "!ach 10 X tags=dlc_required")
        run(feed, "!ach 10 X del=dlc_required")
        self.assertNotIn("10", feed["games"])

    def test_legacy_type_words_still_work(self):
        feed = {"games": {}}
        run(feed, "!shutdown 20 now")
        run(feed, "!ach 20 A unobtainable_100")
        run(feed, "!ach 20 B partial_broken")
        run(feed, "!ach 20 C dlc_required")
        run(feed, "!ach 20 D servers_shutdown")
        game = feed["games"]["20"]
        a = game["achievements"]
        self.assertEqual(a["A"]["obtainability"], "unobtainable")
        self.assertEqual(a["B"]["obtainability"], "broken_but_obtainable")
        self.assertEqual((a["C"].get("obtainability"), a["C"]["tags"]), (None, ["dlc_required"]))
        self.assertEqual((game["shutdown_info"]["achievement_scope"], game["shutdown_info"]["target_achievements"]), ("specific", ["D"]))


class Shutdown(unittest.TestCase):
    def test_scopes_none_specific_all(self):
        feed = {"games": {}}
        run(feed, '!shutdown 30 2027-01-31 scope="Online mode"\nen: Servers close on Jan 31.')
        info = feed["games"]["30"]["shutdown_info"]
        self.assertEqual(
            info,
            {"is_shutdown": True, "shutdown_date": "2027-01-31", "scope": "Online mode", "achievement_scope": "none",
             "target_achievements": [], "summary_en": "Servers close on Jan 31.", "summary_pt": ""},
        )
        self.assertEqual(feed["games"]["30"]["summary_en"], "", "resumo do shutdown fica no bloco dele")

        run(feed, "!shutdown 30 2027-01-31 achievements= RANKED ; COOP;RANKED")
        info = feed["games"]["30"]["shutdown_info"]
        self.assertEqual((info["achievement_scope"], info["target_achievements"]), ("specific", ["RANKED", "COOP"]))
        self.assertEqual(info["summary_en"], "Servers close on Jan 31.", "resumo mantido")
        game = feed["games"]["30"]
        # v2 (app 0.2.14/15) e v1 (até 0.2.13).
        self.assertEqual(game["shutdown"], {"date": "2027-01-31", "scope": "Online mode"})
        self.assertEqual(game["status"], "servers_shutdown")

        run(feed, "!shutdown 30 now achievements=all")
        info = feed["games"]["30"]["shutdown_info"]
        self.assertEqual((info["shutdown_date"], info["achievement_scope"], info["target_achievements"]), (None, "all", []))
        self.assertEqual(feed["games"]["30"]["obtainability"], "unobtainable", "app 0.2.14/15: tudo inatingível")
        self.assertNotIn("all_achievements", feed["games"]["30"], "o v3 não ganha marcação extra")

        run(feed, "!shutdown 30 now achievements=none")
        self.assertEqual(feed["games"]["30"]["shutdown_info"]["achievement_scope"], "none")

    def test_parse_spaces_in_targets_option(self):
        # No Discord a lista vem sem espaços; com espaços o comando ainda precisa funcionar se vier entre aspas.
        feed = {"games": {}}
        run(feed, '!shutdown 30 now achievements="A ; B"')
        self.assertEqual(feed["games"]["30"]["shutdown_info"]["target_achievements"], ["A", "B"])

    def test_game_left_empty_is_removed(self):
        feed = {"games": {"9": {"revision": 4, "summary_en": "", "summary_pt": "", "achievements": {}}}}
        run(feed, "!shutdown 30 now achievements=all")
        self.assertNotIn("9", feed["games"], "jogo vazio antigo sai no próximo comando")
        run(feed, "!removeshutdown 30")
        self.assertNotIn("30", feed["games"], "só tinha o shutdown: o jogo sai do feed")
        run(feed, "!ach 31 X unobtainable")
        run(feed, "!ach 31 X none")
        self.assertNotIn("31", feed["games"], "última conquista desmarcada: o jogo sai")
        run(feed, "!ach 32 X unobtainable")
        run(feed, "!ach 32 Y add=mp_required")
        run(feed, "!remove 32 X")
        self.assertEqual(list(feed["games"]["32"]["achievements"]), ["Y"], "outras marcações ficam")

    def test_remove_shutdown(self):
        feed = {"games": {}}
        run(feed, "!shutdown 30 now achievements=A")
        run(feed, "!ach 30 A unobtainable")
        self.assertTrue(feed["games"]["30"]["achievements"]["A"]["shutdown"])
        run(feed, "!removeshutdown 30")
        game = feed["games"]["30"]  # sobra a conquista A marcada
        for k in ("shutdown_info", "shutdown"):
            self.assertNotIn(k, game)
        self.assertNotIn("shutdown", game["achievements"]["A"])
        self.assertEqual(game["status"], "unobtainable_100", "sobra a obtenção da conquista")
        with self.assertRaises(sync.CommandError):
            run(feed, "!removeshutdown 30")
        run(feed, "!shutdown 30 now")
        run(feed, "!shutdown 30 remove")
        self.assertNotIn("shutdown_info", feed["games"]["30"])

    def test_link_via_ach_option(self):
        feed = {"games": {}}
        with self.assertRaises(sync.CommandError) as ctx:
            run(feed, "!ach 30 A shutdown=yes")
        self.assertIn("no shutdown", str(ctx.exception))
        run(feed, "!shutdown 30 now")
        run(feed, "!ach 30 A;B shutdown=yes")
        run(feed, "!ach 30 A shutdown=no")
        info = feed["games"]["30"]["shutdown_info"]
        self.assertEqual((info["achievement_scope"], info["target_achievements"]), ("specific", ["B"]))

    def test_legacy_game_status(self):
        feed = {"games": {}}
        run(feed, "!game 40 servers_shutdown shutdown=2024-06-30\nen: Off.")
        self.assertEqual(feed["games"]["40"]["shutdown_info"]["shutdown_date"], "2024-06-30")
        run(feed, "!game 41 unobtainable_100")
        self.assertEqual(feed["games"]["41"]["all_achievements"]["obtainability"], "unobtainable")
        with self.assertRaises(sync.CommandError) as ctx:
            run(feed, "!game 42 mp_required")
        self.assertIn("tags go on achievements", str(ctx.exception))


class Errors(unittest.TestCase):
    def test_errors_are_explained(self):
        for text, needle in [
            ("!ach abc X unobtainable", "AppID"),
            ("!ach 10 X obtainability=gone", "Unknown obtainability"),
            ("!ach 10 X tags=Bad!", "lowercase"),
            ("!ach 10 X tags=unobtainable", "not a tag"),
            ("!ach 10 X add=shutdown", "not a tag"),
            ("!ach 10 all shutdown=yes", "achievements=all"),
            ("!shutdown 10 30/06/2024", "YYYY-MM-DD"),
            ("!shutdown 10 remove", "no shutdown"),
            ("!frobnicate", "Unknown command"),
        ]:
            with self.subTest(text=text), self.assertRaises(sync.CommandError) as ctx:
                run({"games": {}}, text)
            self.assertIn(needle, str(ctx.exception))

    def test_empty_target_list(self):
        with self.assertRaises(sync.CommandError) as ctx:
            sync._targets(" ; ;")
        self.assertIn("at least one", str(ctx.exception))

    def test_failed_command_changes_nothing(self):
        feed = {"games": {}}
        with self.assertRaises(sync.CommandError):
            run(feed, "!ach 10 X unobtainable add=Bad!")
        self.assertEqual(feed, {"games": {}})


class Migration(unittest.TestCase):
    def test_v1_feed_is_migrated(self):
        feed = {
            "version": 1,
            "games": {
                "1": {"revision": 2, "status": "unobtainable_100", "summary_en": "x", "achievements": {
                    "MS": {"type": "unobtainable_100", "tags": ["broken", "unobtainable"], "note_en": "n"}}},
                "2": {"revision": 1, "status": "servers_shutdown", "achievements": {"ON": {"type": "servers_shutdown"}},
                      "shutdown_info": {"is_shutdown": True, "shutdown_date": "2027-01-31", "scope": "Entire game"}},
                "3": {"revision": 1, "status": "unobtainable_100", "achievements": {}},
                "4": {"revision": 1, "status": "partial_broken", "achievements": {"DLC": {"type": "dlc_required", "tags": ["missable"]}}},
            },
            "tags": {"teste": {"label_en": "Teste", "breaks_100": True}},
        }
        self.assertTrue(sync.migrate(feed))
        g = feed["games"]
        self.assertEqual(feed["version"], 3)
        self.assertEqual((g["1"]["achievements"]["MS"]["obtainability"], g["1"]["achievements"]["MS"]["tags"]), ("unobtainable", []))
        self.assertNotIn("all_achievements", g["1"], "a conquista já diz o que quebrou")
        info = g["2"]["shutdown_info"]
        self.assertEqual((info["shutdown_date"], info["scope"], info["achievement_scope"], info["target_achievements"]), ("2027-01-31", "Entire game", "specific", ["ON"]))
        self.assertNotIn("ON", g["2"]["achievements"], "conquista só vinculada ao shutdown sai do mapa")
        self.assertEqual(g["3"]["all_achievements"]["obtainability"], "unobtainable")
        self.assertEqual((g["4"]["all_achievements"]["obtainability"], g["4"]["achievements"]["DLC"]["tags"]), ("broken_but_obtainable", ["dlc_required", "missable"]))
        self.assertFalse(feed["tags"]["teste"]["breaks_100"])
        self.assertEqual([g[k]["revision"] for k in "1234"], [2, 1, 1, 1], "revisões não sobem")
        self.assertFalse(sync.migrate(feed), "só uma vez")

    def test_v2_feed_is_migrated(self):
        feed = {
            "version": 2,
            "games": {
                "5": {"revision": 3, "obtainability": "possibly_obtainable", "status": "servers_shutdown",
                      "shutdown": {"date": "2027-01-31", "scope": None},
                      "shutdown_info": {"is_shutdown": True, "shutdown_date": "2027-01-31", "scope": None},
                      "achievements": {"X": {"shutdown": True, "tags": [], "type": "servers_shutdown"}}},
                "6": {"revision": 1, "achievements": {"Y": {"obtainability": "unobtainable", "tags": []}}},
            },
        }
        sync.migrate(feed)
        g5 = feed["games"]["5"]
        self.assertEqual((g5["shutdown_info"]["achievement_scope"], g5["shutdown_info"]["target_achievements"]), ("specific", ["X"]))
        self.assertEqual(g5["all_achievements"]["obtainability"], "possibly_obtainable")
        self.assertEqual(g5["shutdown"], {"date": "2027-01-31", "scope": None}, "v2 continua escrito para o app 0.2.14/15")
        self.assertNotIn("shutdown_info", feed["games"]["6"])


class OfficialSets(unittest.TestCase):
    def setUp(self):
        # Loja da Steam simulada: nome e total de conquistas; o app 999 "não responde".
        self.calls = []

        def info(app_id):
            self.calls.append(app_id)
            return None if app_id == 999 else {"name": f"Game {app_id}", "achievements": app_id % 50, "header": f"https://cdn/{app_id}/header.jpg"}

        original = sync._store_app_info
        sync._store_app_info = info
        self.addCleanup(setattr, sync, "_store_app_info", original)

    def test_create_numbers_sets_seeds_builtins_and_fills_store_info(self):
        feed = {"games": {}}
        reply = run(feed, '!set create tag=franchise apps=374320, 570940;374320 name_en="Dark Souls" name_pt="Dark Souls" desc_en="You will die. A lot." color=rose cover=570940', 5)
        sets = feed["official_sets"]
        # Os 5 que o app trazia embutidos entram junto (1–5); o novo é o 6.
        self.assertEqual(sorted(sets, key=int), ["1", "2", "3", "4", "5", "6"])
        self.assertIn("#6", reply)
        s = sets["6"]
        self.assertEqual((s["tag"], s["color"], s["app_ids"], s["cover"]), ("franchise", "rose", [374320, 570940], 570940))
        self.assertEqual((s["name_en"], s["description_en"]), ("Dark Souls", "You will die. A lot."))
        self.assertEqual(s["apps_info"]["374320"], {"name": "Game 374320", "achievements": 20, "header": "https://cdn/374320/header.jpg"})
        self.assertEqual(s["apps_info"]["570940"]["achievements"], 40)
        self.assertEqual(s["order"], 6, "vai para o fim")
        self.assertEqual(feed["updated_at"], 5)
        run(feed, "!set create tag=others apps=1 name_en=Seven")
        self.assertIn("7", feed["official_sets"])

    def test_old_text_ids_become_numbers(self):
        feed = {"games": {}, "official_sets": {
            "hol": {"tag": "franchise", "app_ids": [1583230], "name_en": "High On Life", "order": 7,
                    "apps_info": {"1583230": {"name": "Old", "achievements": 1}}},
            "valve-classics": {"tag": "developer", "app_ids": [400], "name_en": "Valve", "order": 1},
        }}
        run(feed, "!set edit 2 cover=1583230")
        sets = feed["official_sets"]
        self.assertEqual((sets["1"]["name_en"], sets["2"]["name_en"]), ("Valve", "High On Life"))
        self.assertEqual(sets["2"]["cover"], 1583230)
        self.assertEqual(sets["2"]["apps_info"]["1583230"]["name"], "Game 1583230")

    def test_edit_add_remove_refresh_delete(self):
        feed = {"games": {}, "official_sets": {}}
        run(feed, "!set create tag=franchise apps=1 name_en=Mario cover=1")
        run(feed, "!set addgames 1 apps=2,3,1")
        self.assertEqual(feed["official_sets"]["1"]["app_ids"], [1, 2, 3])
        self.assertEqual(self.calls, [1, 2, 3], "só busca na loja os jogos novos")
        run(feed, "!set removegames #1 apps=2")
        self.assertNotIn("2", feed["official_sets"]["1"]["apps_info"], "jogo removido sai dos dados da loja")
        run(feed, '!set edit 1 tag=developer name_es="Mario Bros" desc_pt="Pulos" cover=none')
        m = feed["official_sets"]["1"]
        self.assertEqual((m["app_ids"], m["tag"], m["name_es"], m["description_pt"], m["name_en"]), ([1, 3], "developer", "Mario Bros", "Pulos", "Mario"))
        self.assertNotIn("cover", m, "cover=none: capa sorteada no app")
        self.calls.clear()
        run(feed, "!set refresh 1")
        self.assertEqual(self.calls, [1, 3])
        self.assertIn("Mario", run(feed, "!set list"))
        self.assertIn('"developer"', run(feed, "!set show 1"))
        run(feed, "!set delete 1")
        self.assertNotIn("1", feed["official_sets"])

    def test_store_failure_does_not_block_the_command(self):
        feed = {"games": {}, "official_sets": {}}
        reply = run(feed, "!set create tag=others apps=999,5 name_en=X")
        self.assertIn("didn't answer for 1", reply)
        self.assertEqual(list(feed["official_sets"]["1"]["apps_info"]), ["5"])

    def test_errors(self):
        feed = {"games": {}, "official_sets": {}}
        run(feed, "!set create tag=franchise apps=1 name_en=X")
        for text in (
            "!set create x1 tag=franchise apps=1 name_en=X",  # o bot é quem numera
            "!set create tag=genre apps=1 name_en=X",  # tag inválida
            "!set create tag=others name_en=X",  # sem jogos
            "!set create tag=others apps=1",  # sem nome
            "!set edit 9 name_en=X",
            "!set edit abc name_en=X",
            "!set edit 1",  # nada para mudar
            "!set create tag=others apps=abc name_en=X",
            "!set create tag=others apps=1 name_en=X color=pink",
            "!set edit 1 cover=abc",
            "!set removegames 1 apps=1",  # ficaria vazio
            "!set frobnicate 1",
        ):
            with self.assertRaises(sync.CommandError, msg=text):
                run(feed, text)
        self.assertIn("built-in", run({"games": {}}, "!set list"))

    def test_key_inside_quotes_is_part_of_the_value(self):
        feed = {"games": {}, "official_sets": {}}
        run(feed, '!set create tag=others apps=1 name_en="Q" desc_pt="Morra muito, en=teste"')
        self.assertEqual(feed["official_sets"]["1"]["description_pt"], "Morra muito, en=teste")


class Tags(unittest.TestCase):
    def test_label_rename_and_remove(self):
        feed = {"games": {}}
        run(feed, "!tag add grindy\nen: Very grindy\npt: Muito grind", 2)
        self.assertEqual(feed["tags"]["grindy"], {"label_en": "Very grindy", "label_pt": "Muito grind", "breaks_100": False})
        run(feed, "!ach 10 all add=grindy", 3)
        self.assertEqual(feed["games"]["10"]["revision"], 1)
        # Renomear a tag sobe a revisão de quem usa (o app mostra o nome novo).
        run(feed, "!tag add grindy\nen: Extremely grindy", 4)
        self.assertEqual((feed["tags"]["grindy"]["label_en"], feed["games"]["10"]["revision"]), ("Extremely grindy", 2))
        self.assertIn("grindy", run(feed, "!tags", 5))
        # Em uso (no alvo all): não apaga; depois de remover o jogo, apaga.
        with self.assertRaises(sync.CommandError):
            run(feed, "!tag remove grindy", 6)
        run(feed, "!remove 10", 7)
        run(feed, "!tag remove grindy", 8)
        self.assertEqual(feed["tags"], {})

    def test_clearwarning_marks_fixed_and_bumps_revision(self):
        feed = {"version": 3, "games": {}}
        sync.apply_command(feed, sync.parse_command("!ach 10 apiname=Pedro Approbato;ACH_2 obtainability=unobtainable add=mp_required"), 0)
        rev = feed["games"]["10"]["revision"]
        sync.apply_command(feed, sync.parse_command("!clearwarning 10 apiname=Pedro Approbato"), 0)
        g = feed["games"]["10"]
        self.assertGreater(g["revision"], rev)
        # Tag fica; obtenção sai.
        self.assertNotIn("obtainability", g["achievements"]["Pedro Approbato"])
        self.assertEqual(g["achievements"]["Pedro Approbato"]["tags"], ["mp_required"])
        self.assertEqual(g["achievements"]["ACH_2"]["obtainability"], "unobtainable")
        # obtainability=fixed (e o posicional `fixed`) também limpam.
        sync.apply_command(feed, sync.parse_command("!ach 10 ACH_2 obtainability=fixed"), 0)
        self.assertNotIn("obtainability", feed["games"]["10"]["achievements"]["ACH_2"])
        sync.apply_command(feed, sync.parse_command("!ach 10 all unobtainable"), 0)
        sync.apply_command(feed, sync.parse_command("!fix 10 all"), 0)
        self.assertNotIn("all_achievements", feed["games"]["10"])

    def test_date_sensitive_date(self):
        feed = {"version": 3, "games": {}}
        sync.apply_command(feed, sync.parse_command("!ach 10 apiname=Xmas Event;ACH_2 date=2026-12-25"), 0)
        a = feed["games"]["10"]["achievements"]["Xmas Event"]
        self.assertEqual((a["available_date"], a["tags"]), ("2026-12-25", ["date_sensitive"]))
        with self.assertRaises(sync.CommandError):
            sync.apply_command(feed, sync.parse_command("!ach 10 ACH_2 date=25/12"), 0)
        sync.apply_command(feed, sync.parse_command("!ach 10 ACH_2 date=none"), 0)
        self.assertNotIn("available_date", feed["games"]["10"]["achievements"]["ACH_2"])
        sync.apply_command(feed, sync.parse_command("!ach 10 all date=2027-01-01"), 0)
        self.assertEqual(feed["games"]["10"]["all_achievements"]["available_date"], "2027-01-01")

    def test_date_frequency(self):
        feed = {"version": 3, "games": {}}
        sync.apply_command(feed, sync.parse_command("!ach 10 apiname=Xmas Event date=2026-12-25 frequency=yearly"), 0)
        a = feed["games"]["10"]["achievements"]["Xmas Event"]
        self.assertEqual((a["available_date"], a["date_frequency"]), ("2026-12-25", "yearly"))
        sync.apply_command(feed, sync.parse_command("!ach 10 apiname=Xmas Event frequency=once"), 0)
        self.assertNotIn("date_frequency", feed["games"]["10"]["achievements"]["Xmas Event"])
        with self.assertRaises(sync.CommandError):
            sync.apply_command(feed, sync.parse_command("!ach 10 OTHER frequency=yearly"), 0)
        with self.assertRaises(sync.CommandError):
            sync.apply_command(feed, sync.parse_command("!ach 10 apiname=Xmas Event frequency=weekly"), 0)

    def _fake_steam(self, items):
        """Troca a consulta à Steam por um dicionário (sem rede nos testes)."""
        original = sync._steam_store_item
        sync._steam_store_item = lambda app_id: items.get(app_id, {"success": 15})
        self.addCleanup(setattr, sync, "_steam_store_item", original)

    def test_dlc_app_id(self):
        dlc = lambda name, parent: {"success": 1, "type": 4, "name": name, "related_items": {"parent_appid": parent}}
        self._fake_steam({456780: dlc("Expansion Pack I", 219150), 111: dlc("Other Pack", 219150), 222: dlc("Ten Pack", 10),
                          333: dlc("Wrong Game Pack", 999), 444: {"success": 1, "type": 0, "name": "A Game"}})
        feed = {"version": 3, "games": {}}
        # dlc_name digitado é ignorado: o nome vem da Steam.
        sync.apply_command(
            feed,
            sync.parse_command('!setwarning 219150 apiname=Pedro Approbato;Conquista DLC 1 tags=[dlc_required] dlc_app_id=456780 dlc_name="Typo Pack"'),
            0,
        )
        achs = lambda: feed["games"]["219150"]["achievements"]
        for api in ("Pedro Approbato", "Conquista DLC 1"):
            a = achs()[api]
            self.assertEqual((a["dlc_app_id"], a["dlc_name"], a["tags"]), (456780, "Expansion Pack I", ["dlc_required"]))
            self.assertNotIn("obtainability", a, "dlc_required é classificatória")
        # Só os alvos recebem; dlc_app_id sozinho põe a tag e o nome.
        sync.apply_command(feed, sync.parse_command("!ach 219150 apiname=Outra dlc_app_id=111"), 0)
        self.assertEqual((achs()["Outra"]["dlc_app_id"], achs()["Outra"]["dlc_name"], achs()["Outra"]["tags"]), (111, "Other Pack", ["dlc_required"]))
        self.assertEqual(achs()["Pedro Approbato"]["dlc_app_id"], 456780)
        # all
        sync.apply_command(feed, sync.parse_command("!ach 10 all dlc_app_id=222"), 0)
        self.assertEqual(feed["games"]["10"]["all_achievements"]["dlc_name"], "Ten Pack")
        # Inválidos: formato, desconhecido na Steam, não é DLC, DLC de outro jogo — nada gravado.
        before = json.dumps(feed, sort_keys=True)
        for bad in ("abc", "0", "-5", "1.5", "99999999999", "555", "444", "333"):
            with self.subTest(bad=bad), self.assertRaises(sync.CommandError):
                sync.apply_command(feed, sync.parse_command(f"!ach 219150 apiname=Outra dlc_app_id={bad}"), 0)
        self.assertEqual(json.dumps(feed, sort_keys=True), before)
        # Remover
        sync.apply_command(feed, sync.parse_command("!ach 219150 apiname=Pedro Approbato dlc_app_id=none"), 0)
        self.assertNotIn("dlc_app_id", achs()["Pedro Approbato"])
        self.assertNotIn("dlc_name", achs()["Pedro Approbato"])
        sync.apply_command(feed, sync.parse_command("!ach 219150 apiname=Conquista DLC 1 del=dlc_required"), 0)
        self.assertFalse({"dlc_app_id", "dlc_name"} & set(achs().get("Conquista DLC 1", {})))

    def test_dlc_steam_offline_changes_nothing(self):
        def offline(app_id):
            raise sync.CommandError("Couldn't reach Steam")
        original = sync._steam_store_item
        sync._steam_store_item = offline
        self.addCleanup(setattr, sync, "_steam_store_item", original)
        feed = {"version": 3, "games": {}}
        with self.assertRaises(sync.CommandError):
            sync.apply_command(feed, sync.parse_command("!ach 5 apiname=X dlc_app_id=7"), 0)
        self.assertEqual(feed["games"], {})

    def test_cleartags(self):
        dlc = {"success": 1, "type": 4, "name": "Pack", "related_items": {"parent_appid": 7}}
        self._fake_steam({70: dlc})
        feed = {"version": 3, "games": {}}
        run = lambda text: sync.apply_command(feed, sync.parse_command(text), 0)
        run("!ach 7 apiname=Boss One;Boss Two obtainability=unobtainable add=mp_required,speedrun dlc_app_id=70\nen: Needs the pack")
        run("!ach 7 apiname=Xmas date=2026-12-25 frequency=yearly")
        run("!ach 7 apiname=Only Tags add=mp_required")
        run("!cleartags 7 apiname=Boss One;Xmas;Only Tags")
        achs = feed["games"]["7"]["achievements"]
        boss = achs["Boss One"]
        self.assertEqual(boss["tags"], [])
        self.assertFalse({"dlc_app_id", "dlc_name"} & set(boss), "DLC sai junto com a tag")
        self.assertEqual((boss["obtainability"], boss["note_en"]), ("unobtainable", "Needs the pack"), "obtenção e nota ficam")
        self.assertNotIn("Xmas", achs, "só tinha tag e data: a marcação some")
        self.assertNotIn("Only Tags", achs)
        self.assertEqual((achs["Boss Two"]["tags"], achs["Boss Two"]["dlc_app_id"]), (["mp_required", "speedrun", "dlc_required"], 70), "fora dos alvos: intacta")
        # all e aliases
        run("!ach 7 all add=dlc_required")
        run("!notags 7 all")
        self.assertNotIn("all_achievements", feed["games"]["7"])
        self.assertIn("cleartags", sync.HELP)

    def test_tag_validation(self):
        for text in ["!tag add servers_shutdown", "!tag add shutdown", "!tag add Bad!Key", "!tag add mp_required"]:
            with self.subTest(text=text), self.assertRaises(sync.CommandError):
                run({"games": {}}, text)

    def test_show_hides_legacy_fields_and_help(self):
        feed = {"games": {}}
        self.assertIn("No warning", run(feed, "!show 5"))
        run(feed, "!ach 5 X unobtainable")
        run(feed, "!shutdown 5 now achievements=X")
        shown = run(feed, "!show 5")
        self.assertIn('"obtainability": "unobtainable"', shown)
        self.assertIn('"achievement_scope": "specific"', shown)
        for legacy in ('"type"', '"status"', '"is_shutdown"', '"shutdown":'):
            self.assertNotIn(legacy, shown)
        self.assertIn("!removeshutdown", run(feed, "!help"))


class WorkerMessages(unittest.TestCase):
    def test_reads_only_own_interaction_messages(self):
        block = "✅ Queued:\n```text\n!ach 5 X unobtainable\nen: Online only.\n```"
        own = {"author": {"id": "app"}, "interaction_metadata": {"user": {"id": "u1"}}, "content": block}
        cmd, user = sync.worker_command(own, "app")
        self.assertEqual((cmd.name, cmd.args, cmd.en, user), ("ach", ["5", "X", "unobtainable"], "Online only.", "u1"))
        # Outro bot, sem interação ou sem bloco: ignorado.
        self.assertIsNone(sync.worker_command({**own, "author": {"id": "other"}}, "app"))
        self.assertIsNone(sync.worker_command({"author": {"id": "app"}, "content": block}, "app"))
        self.assertIsNone(sync.worker_command({**own, "content": "hello"}, "app"))


class RoleOnly(unittest.TestCase):
    def test_only_role_members_pass(self):
        ROLE = "1574927607231815760"

        class Members:
            def member_roles(self, guild, user):
                return [ROLE] if user == "has-role" else ["other-role"]

        d = Members()
        self.assertTrue(sync.is_admin_id(d, "has-role", "g", set(), ROLE))
        for user in ("330805976192253952", "no-role"):
            self.assertFalse(sync.is_admin_id(d, user, "g", set(), ROLE))
        # Mensagem de outro bot nunca vale, mesmo com o cargo.
        self.assertFalse(sync.is_admin(d, {"author": {"id": "has-role", "bot": True}}, "g", set(), ROLE))


class AppCommands(unittest.TestCase):
    """Comandos de uma linha do Flag mode do app (colados no /apply)."""

    def test_single_line_notes(self):
        feed = {"games": {}}
        run(feed, '!ach 620 apiname=ACH_1;Pedro Approbato obtainability=unobtainable add=mp_required | en="Needs co-op." | pt="Precisa de co-op."')
        a = feed["games"]["620"]["achievements"]["Pedro Approbato"]
        self.assertEqual((a["obtainability"], a["tags"], a["note_en"], a["note_pt"]), ("unobtainable", ["mp_required"], "Needs co-op.", "Precisa de co-op."))
        run(feed, '!shutdown 620 2027-01-31 scope="Online mode" achievements=ACH_1 | en="Servers off." | pt="Servidores desligados."')
        info = feed["games"]["620"]["shutdown_info"]
        self.assertEqual((info["scope"], info["target_achievements"], info["summary_pt"]), ("Online mode", ["ACH_1"], "Servidores desligados."))


class Flaggers(unittest.TestCase):
    SID = "76561198000000001"

    def test_add_list_remove(self):
        feed = {"games": {}}
        run(feed, f"!allowflagger {self.SID}")
        run(feed, "!addflagger 76561198000000000")
        self.assertEqual(feed["allowed_flaggers"], ["76561198000000000", self.SID])
        self.assertIn("already", run(feed, f"!allowflagger {self.SID}"))
        self.assertIn(self.SID, run(feed, "!listflaggers"))
        run(feed, f"!removeflagger {self.SID}")
        self.assertEqual(feed["allowed_flaggers"], ["76561198000000000"])
        with self.assertRaises(sync.CommandError):
            run(feed, f"!removeflagger {self.SID}")

    def test_validates_steam_id64(self):
        for bad in ("!allowflagger 123", "!allowflagger 7656119800000000x", "!allowflagger 12345678901234567", "!allowflagger"):
            with self.assertRaises(sync.CommandError, msg=bad):
                run({"games": {}}, bad)

    def test_list_empty(self):
        self.assertIn("No SteamID64", run({"games": {}}, "!flaggers"))


class FakeDiscord:
    """Canal simulado: guarda reações e respostas."""

    def __init__(self, messages):
        self.messages = messages
        self.reactions, self.replies = [], []

    def __call__(self, token):
        return self

    def request(self, method, path, body=None):
        return {"guild_id": "g1"}

    def messages_after(self, channel, after):
        return [m for m in self.messages if after is None or int(m["id"]) > int(after)]

    def member_roles(self, guild, user):
        return ["admin-role"] if user == "u-role" else []

    def react(self, channel, message, emoji):
        self.reactions.append((message, emoji))

    def reply(self, channel, message, text):
        self.replies.append((message, text))


class RunFlow(unittest.TestCase):
    def test_end_to_end_with_admin_check_and_state(self):
        msgs = [
            {"id": "1", "author": {"id": "u-admin", "username": "pedro"}, "content": "!shutdown 219150 2024-06-30\nen: Servers off."},
            {"id": "2", "author": {"id": "u-random", "username": "x"}, "content": "!remove 219150"},
            {"id": "3", "author": {"id": "u-role", "username": "mod"}, "content": "!ach 219150 ONLINE shutdown=yes add=mp_required\nen: Online only."},
            {"id": "4", "author": {"id": "u-admin", "username": "pedro"}, "content": "!ach 777 X obtainability=gone"},  # erro
            {"id": "5", "author": {"id": "u-admin", "username": "pedro"}, "content": "good morning"},
            # Resposta do Worker a um /ach de um admin.
            {"id": "6", "author": {"id": "app-1", "bot": True}, "interaction_metadata": {"user": {"id": "u-admin"}},
             "content": "✅ Queued\n```text\n!ach 219150 RANKED unobtainable\nen: Ranked only.\n```"},
            # Mesmo formato, mas de quem não é admin.
            {"id": "7", "author": {"id": "app-1", "bot": True}, "interaction_metadata": {"user": {"id": "u-random"}},
             "content": "```text\n!remove 219150\n```"},
        ]
        fake = FakeDiscord(msgs)
        with tempfile.TemporaryDirectory() as tmp:
            feed_path, state_path = Path(tmp, "feed.json"), Path(tmp, "state.json")
            os.environ.update(
                DISCORD_BOT_TOKEN="t", DISCORD_CHANNEL_ID="c", DISCORD_ADMIN_USER_IDS="u-admin",
                DISCORD_ADMIN_ROLE_ID="admin-role", DISCORD_APPLICATION_ID="app-1", FEED_PATH=str(feed_path), STATE_PATH=str(state_path),
            )
            original = sync.Discord
            sync.Discord = fake
            try:
                self.assertEqual(sync.run(), 0)
            finally:
                sync.Discord = original

            feed = json.loads(feed_path.read_text(encoding="utf8"))
            game = feed["games"]["219150"]
            self.assertEqual(game["revision"], 3)                      # !shutdown + !ach (cargo admin) + /ach (Worker)
            self.assertTrue(game["achievements"]["ONLINE"]["shutdown"])
            self.assertEqual(game["achievements"]["RANKED"]["obtainability"], "unobtainable")
            self.assertNotIn("777", feed["games"])                     # comando com erro não grava nada
            self.assertEqual(json.loads(state_path.read_text())["last_message_id"], "7")
            self.assertEqual(fake.reactions, [("1", "✅"), ("2", "⛔"), ("3", "✅"), ("4", "❌"), ("6", "✅"), ("7", "⛔")])
            self.assertTrue(fake.replies and fake.replies[0][0] == "4")

            # 2ª rodada: nada novo → nada muda e ninguém é respondido de novo.
            fake.reactions.clear()
            sync.Discord = fake
            try:
                sync.run()
            finally:
                sync.Discord = original
            self.assertEqual(fake.reactions, [])


class Badges(unittest.TestCase):
    PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 100
    URL = "https://cdn.discordapp.com/attachments/1/2/star.png?ex=abc&is=def&hm=123&"

    def setUp(self):
        self.fetched = []
        self.data = self.PNG

        def fetch(url):
            self.fetched.append(url)
            return self.data

        original = sync._fetch_badge_image
        sync._fetch_badge_image = fetch
        self.addCleanup(setattr, sync, "_fetch_badge_image", original)

    def create(self, feed, extra=""):
        return run(feed, f'!badge create name_en="Beta Tester" name_pt=Testador desc_en="Was here early" {extra} image_url={self.URL}'.replace("  ", " "), 7)

    def test_create_numbers_badges_and_writes_feed_block_and_file_op(self):
        feed = {"games": {}}
        reply = self.create(feed)
        self.assertIn("#1", reply)
        self.assertEqual(self.fetched, [self.URL])
        b = feed["badges"]["1"]
        self.assertEqual((b["name_en"], b["name_pt"], b["name_es"], b["description_en"], b["order"], b["steam_ids"]), ("Beta Tester", "Testador", "", "Was here early", 1, []))
        self.assertRegex(b["image"], r"^badge-1-[0-9a-f]{8}\.png$")
        self.assertTrue(sync.BADGE_FILE.match(b["image"]))
        self.assertEqual(sync.BADGE_FILE_OPS, [("write", b["image"], self.PNG)])
        self.assertEqual((feed["version"], feed["updated_at"]), (3, 7))
        self.create(feed, "order=5")
        self.assertEqual(sorted(feed["badges"], key=int), ["1", "2"])
        self.assertEqual(feed["badges"]["2"]["order"], 5)
        run(feed, "!badge delete 2")
        self.create(feed)
        self.assertEqual(sorted(feed["badges"], key=int), ["1", "2"], "o número do último apagado é reaproveitado")

    def test_create_validation(self):
        feed = {"games": {}}
        for text in (
            "!badge create image_url=" + self.URL,                                   # sem nome
            '!badge create name_en="X"',                                             # sem imagem
            '!badge create 3 name_en="X" image_url=' + self.URL,                     # create não leva número
            '!badge create name_en="' + "X" * 41 + '" image_url=' + self.URL,
            '!badge create name_en="X" order=abc image_url=' + self.URL,
            '!badge create name_en="X" image_url=https://evil.example/a.png',
            '!badge create name_en="X" image_url=http://cdn.discordapp.com/attachments/1/2/a.png',
            '!badge create name_en="X" image_url=https://cdn.discordapp.com.evil.example/attachments/1/2/a.png',
            '!badge create name_en="X" image_url=https://user@cdn.discordapp.com/attachments/1/2/a.png',
            "!badge", "!badge nope",
        ):
            self.fetched.clear()
            with self.assertRaises(sync.CommandError, msg=text):
                run(feed, text)
        self.assertNotIn("badges", feed)

    def test_image_checks_by_content(self):
        feed = {"games": {}}
        for data, ok in (
            (b"GIF89a" + b"x" * 20, True),
            (b"\xff\xd8\xff\xe0" + b"x" * 20, True),
            (b"RIFF\x00\x00\x00\x00WEBPVP8 ", True),
            (b"<svg xmlns='http://www.w3.org/2000/svg'/>", False),
            (b"MZ\x90\x00" + b"x" * 20, False),
            (self.PNG + b"x" * sync.BADGE_MAX_IMAGE_BYTES, False),
            (b"", False),
        ):
            self.data = data
            if ok:
                self.create(feed)
            else:
                with self.assertRaises(sync.CommandError):
                    self.create(feed)
        self.assertEqual({b["image"].rsplit(".", 1)[1] for b in feed["badges"].values()}, {"gif", "jpg", "webp"})

    def test_real_fetch_refuses_other_hosts_before_connecting(self):
        for url in ("https://evil.example/a.png", "http://cdn.discordapp.com/a.png", "https://cdn.discordapp.com:8443/a.png", "file:///etc/passwd", "https://127.0.0.1/a.png"):
            with self.assertRaises(sync.CommandError, msg=url):
                REAL_FETCH(url)

    def test_give_remove_edit_delete_list_show(self):
        feed = {"games": {}}
        self.create(feed)
        old_image = feed["badges"]["1"]["image"]
        run(feed, "!badge give 1 steam_id=76561198000000001")
        run(feed, "!badge give #1 steam_id=76561198000000002")
        self.assertEqual(feed["badges"]["1"]["steam_ids"], ["76561198000000001", "76561198000000002"])
        with self.assertRaises(sync.CommandError):
            run(feed, "!badge give 1 steam_id=76561198000000001")          # já tem
        with self.assertRaises(sync.CommandError):
            run(feed, "!badge give 1 steam_id=123")                        # SteamID inválido
        with self.assertRaises(sync.CommandError):
            run(feed, "!badge give 9 steam_id=76561198000000001")          # badge inexistente
        with self.assertRaises(sync.CommandError):
            run(feed, "!badge remove 1 steam_id=76561198000000009")        # não tem
        run(feed, "!badge remove 1 steam_id=76561198000000001")
        self.assertEqual(feed["badges"]["1"]["steam_ids"], ["76561198000000002"])

        run(feed, '!badge edit 1 name_es="Probador" order=4')
        self.assertEqual((feed["badges"]["1"]["name_es"], feed["badges"]["1"]["order"], feed["badges"]["1"]["name_en"]), ("Probador", 4, "Beta Tester"))
        self.assertEqual(feed["badges"]["1"]["image"], old_image)
        self.assertEqual(sync.BADGE_FILE_OPS, [], "editar texto não mexe nas imagens")
        with self.assertRaises(sync.CommandError):
            run(feed, "!badge edit 1")
        self.data = self.PNG + b"different"
        run(feed, f"!badge edit 1 image_url={self.URL}")
        new_image = feed["badges"]["1"]["image"]
        self.assertNotEqual(new_image, old_image)
        self.assertEqual(sync.BADGE_FILE_OPS, [("delete", old_image), ("write", new_image, self.data)])

        self.assertIn("`#1` Beta Tester — 1 players", run(feed, "!badge list"))
        self.assertIn('"steam_ids"', run(feed, "!badge show 1"))
        before = json.dumps(feed, sort_keys=True)
        run(feed, "!badge list")
        self.assertEqual(json.dumps(feed, sort_keys=True), before, "list/show não mudam nada")
        run(feed, "!badge delete 1")
        self.assertEqual(feed["badges"], {})
        self.assertEqual(sync.BADGE_FILE_OPS, [("delete", new_image)])
        self.assertIn("No badges", run(feed, "!badge list"))

    def test_failed_command_leaves_feed_untouched(self):
        feed = {"games": {}}
        self.create(feed)
        before = json.dumps(feed, sort_keys=True)
        with self.assertRaises(sync.CommandError):
            run(feed, f'!badge edit 1 name_en="Ok" order=x image_url={self.URL}')
        self.assertEqual(json.dumps(feed, sort_keys=True), before)

    def test_run_flow_writes_files_and_only_for_admins(self):
        worker_block = f"```text\n!badge create name_en=\"Beta Tester\" image_url={self.URL}\n```"
        msgs = [
            {"id": "1", "author": {"id": "app-1", "bot": True}, "interaction_metadata": {"user": {"id": "u-admin"}}, "content": "✅ Queued\n" + worker_block},
            {"id": "2", "author": {"id": "app-1", "bot": True}, "interaction_metadata": {"user": {"id": "u-random"}}, "content": worker_block},
            {"id": "3", "author": {"id": "u-admin", "username": "pedro"}, "content": "!badge give 1 steam_id=76561198000000001"},
            {"id": "4", "author": {"id": "u-random", "username": "x"}, "content": "!badge delete 1"},
        ]
        fake = FakeDiscord(msgs)
        with tempfile.TemporaryDirectory() as tmp:
            feed_path, state_path = Path(tmp, "feed.json"), Path(tmp, "state.json")
            os.environ.update(
                DISCORD_BOT_TOKEN="t", DISCORD_CHANNEL_ID="c", DISCORD_ADMIN_USER_IDS="u-admin",
                DISCORD_ADMIN_ROLE_ID="admin-role", DISCORD_APPLICATION_ID="app-1", FEED_PATH=str(feed_path), STATE_PATH=str(state_path),
            )
            original = sync.Discord
            sync.Discord = fake
            try:
                self.assertEqual(sync.run(), 0)
            finally:
                sync.Discord = original
            feed = json.loads(feed_path.read_text(encoding="utf8"))
            self.assertEqual(sorted(feed["badges"]), ["1"])
            badge = feed["badges"]["1"]
            self.assertEqual(badge["steam_ids"], ["76561198000000001"])
            self.assertEqual(Path(tmp, "badges", badge["image"]).read_bytes(), self.PNG)
            self.assertEqual([p.name for p in Path(tmp, "badges").iterdir()], [badge["image"]])
            self.assertEqual(fake.reactions, [("1", "✅"), ("2", "⛔"), ("3", "✅"), ("4", "⛔")])


class Groups(unittest.TestCase):
    def test_group_assign_and_remove(self):
        feed = {"games": {}, "tags": {}}
        run(feed, '!ach 100 apiname=Ice Cold;Snow Day group="Ice Level" group_type=update group_order=2')
        g = lambda: feed["games"]["100"]
        self.assertEqual(g()["achievement_groups"]["Ice Cold"], {"group_name": "Ice Level", "group_type": "update", "group_order": 2})
        self.assertEqual(g()["achievements"], {}, "agrupar não cria marcação de aviso")
        # Só o tipo/ordem muda o grupo existente.
        run(feed, "!ach 100 apiname=Ice Cold group_type=dlc")
        self.assertEqual(g()["achievement_groups"]["Ice Cold"]["group_type"], "dlc")
        run(feed, "!ach 100 apiname=Snow Day group=none")
        self.assertNotIn("Snow Day", g()["achievement_groups"])
        run(feed, "!ach 100 apiname=Ice Cold group=none")
        # Sem mais nada marcado, o jogo sai do feed.
        self.assertNotIn("100", feed["games"])

    def test_group_errors_and_mixed_with_tags(self):
        feed = {"games": {}, "tags": {}}
        with self.assertRaises(sync.CommandError):
            run(feed, "!ach 100 apiname=A group_type=weird group=X")
        with self.assertRaises(sync.CommandError):
            run(feed, "!ach 100 apiname=A group_order=3")
        run(feed, '!ach 100 apiname=A add=mp_required group="Co-op"')
        g = feed["games"]["100"]
        self.assertEqual(g["achievements"]["A"]["tags"], ["mp_required"])
        self.assertEqual(g["achievement_groups"]["A"]["group_name"], "Co-op")


if __name__ == "__main__":
    unittest.main()
