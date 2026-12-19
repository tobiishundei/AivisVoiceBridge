"""Dictionary storage, compatibility, bounded conversion and local UI regression."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from services.dictionary_manager import DictionaryManager
from services.dictionary_store import DictionaryStore, DictionaryError, decode_entries


class DictionaryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "dictionaries"
        self.store = DictionaryStore(self.root)
        self.put("common/common.json", {"OBS": "common", "A": "B", "B": "C"})
        self.put("game/minecraft/dictionary.json", {"OBS": "game", "MC": "Minecraft"})
        self.put("game/other/dictionary.json", {"OnlyOther": "other"})

    def put(self, name, entries):
        target = self.root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
        return target

    def snapshot(self, game="minecraft"):
        return self.store.snapshot(game)

    def edit(self, **data):
        self.store.edit_personal(self.snapshot(), data)

    def test_legacy_priority_and_order(self):
        self.put("personal/Z.json", {"OBS": "first"})
        self.put("personal/a.json", {"OBS": "personal"})
        snap = self.snapshot()
        self.assertFalse(snap.errors)
        self.assertEqual(snap.entries["OBS"], "personal")
        self.assertEqual(snap.origins["OBS"], "personal/a.json")
        manager = DictionaryManager(self.root)
        manager.load("minecraft")
        self.assertEqual(manager.process("ＯＢＳ A wwwww 8888"), "personal C www 888")
        self.assertEqual(manager.dictionary, snap.entries)

    def test_no_game_never_reads_other_games(self):
        snap = self.snapshot("")
        self.assertFalse(snap.errors)
        self.assertNotIn("MC", snap.entries)
        self.assertNotIn("OnlyOther", snap.entries)
        self.assertTrue(self.snapshot("../personal").errors)

    def test_missing_personal_is_valid(self):
        snap = self.snapshot()
        self.assertFalse(snap.errors)
        self.assertEqual(snap.groups["personal"].merged, {})

    def test_add_edit_delete_and_backup(self):
        self.edit(operation="add", revision=None, key="AVB", reading="エーブイビー")
        path = self.root/"personal/personal.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(path.read_text()), {"AVB":"エーブイビー"})
        original = path.read_bytes()
        row = self.snapshot().list_rows("personal", "", 1)["rows"][0]
        self.edit(operation="edit", source=row["source"], before="AVB", revision=row["revision"],
                  key="AVB", reading="AVB reading")
        self.assertEqual((path.parent/".personal.json.avb-backup").read_bytes(), original)
        self.assertEqual(self.snapshot().entries["AVB"], "AVB reading")
        with self.assertRaises(DictionaryError):
            self.edit(operation="delete", source=row["source"], before="AVB", revision=row["revision"], confirm=True)
        row = self.snapshot().list_rows("personal", "reading", 1)["rows"][0]
        self.edit(operation="delete",source=row["source"],before="AVB",revision=row["revision"],confirm=True)
        self.assertEqual(json.loads(path.read_text()), {})
        self.assertNotIn("AVB", self.snapshot().entries)

    def test_per_source_delete_reveals_lower_priority(self):
        self.put("personal/x.json", {"OBS":"local x"})
        self.put("personal/y.json", {"OBS":"local y"})
        rows = self.snapshot().list_rows("personal","obs",1)["rows"]
        self.assertEqual([r["effective"] for r in rows], [False,True])
        row = rows[1]
        self.edit(operation="delete",source=row["source"],before=row["key"],revision=row["revision"],confirm=True)
        self.assertEqual(self.snapshot().entries["OBS"],"local x")

    def test_exclusive_group_writable_personal_directory_and_file(self):
        path = self.put("personal/personal.json", {"word":"old"})
        self.root.chmod(0o775)
        path.parent.chmod(0o775)
        path.chmod(0o664)
        row = self.snapshot().list_rows("personal","",1)["rows"][0]
        with patch("services.dictionary_store._exclusive_user_group", return_value=True):
            self.edit(operation="edit",source=row["source"],before="word",key="word",
                      reading="new",revision=row["revision"])
        self.assertEqual(json.loads(path.read_text()),{"word":"new"})
        self.assertEqual(path.stat().st_mode & 0o777,0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777,0o775)
        self.assertEqual(self.root.stat().st_mode & 0o777,0o775)

    def test_other_group_world_writable_and_acl_rejected(self):
        path = self.put("personal/personal.json", {"word":"old"})
        row = self.snapshot().list_rows("personal","",1)["rows"][0]
        def edit():
            self.edit(operation="edit",source=row["source"],before="word",key="word",
                      reading="new",revision=row["revision"])
        path.parent.chmod(0o775)
        with patch("services.dictionary_store._exclusive_user_group", return_value=False), self.assertRaises(DictionaryError):
            edit()
        path.parent.chmod(0o777)
        with patch("services.dictionary_store._exclusive_user_group", return_value=True), self.assertRaises(DictionaryError):
            edit()
        path.parent.chmod(0o755)
        path.chmod(0o666)
        with self.assertRaises(DictionaryError):
            edit()
        path.chmod(0o644)
        with patch("services.dictionary_store.os.listxattr", return_value=["system.posix_acl_access"]), self.assertRaises(DictionaryError):
            edit()
        self.assertEqual(json.loads(path.read_text()),{"word":"old"})

    def test_duplicate_and_stale_are_non_destructive(self):
        path = self.put("personal/personal.json", {"word":"old"})
        data = path.read_bytes()
        snap = self.snapshot()
        rev = snap.list_rows("personal","",1)["default_revision"]
        with self.assertRaises(DictionaryError):
            self.edit(operation="add",revision=rev,key="word",reading="new")
        self.assertEqual(path.read_bytes(),data)
        path.write_text('{"word":"manual"}')
        with self.assertRaises(DictionaryError):
            self.store.edit_personal(snap,dict(operation="edit",source="personal/personal.json",before="word",key="word",reading="new",revision=rev))
        self.assertEqual(json.loads(path.read_text()),{"word":"manual"})

    def test_invalid_files_are_reported_and_other_files_survive(self):
        path = self.put("personal/personal.json", {"word":"valid"})
        bad = self.root/"personal/bad.json"
        bad.write_text('{"x":"a","x":"b"}')
        snap = self.snapshot()
        self.assertTrue(snap.errors)
        self.assertEqual(snap.entries["word"],"valid")
        self.assertIn("OBS",snap.entries)
        with self.assertRaises(DictionaryError):
            self.edit(operation="add",revision=None,key="new",reading="reading")
        self.assertEqual(json.loads(path.read_text()),{"word":"valid"})
        self.assertIn("重複",snap.errors[0])

    def test_links_and_path_traversal_are_rejected(self):
        outside = self.root.parent/"outside.json"
        outside.write_text('{"LEAK":"private"}')
        personal = self.root/"personal"
        personal.mkdir()
        (personal/"link.json").symlink_to(outside)
        os.link(outside, personal/"hard.json")
        snap = self.snapshot()
        self.assertTrue(snap.errors)
        self.assertNotIn("LEAK",snap.entries)
        with self.assertRaises(DictionaryError):
            self.edit(operation="edit",source="../outside.json",before="LEAK",key="LEAK",reading="bad",revision=None)
        self.assertEqual(json.loads(outside.read_text()),{"LEAK":"private"})

    def test_symlink_parent_prevents_creation(self):
        outside=self.root.parent/"other"
        outside.mkdir()
        (self.root/"personal").symlink_to(outside,target_is_directory=True)
        self.assertTrue(self.snapshot().errors)
        with self.assertRaises(DictionaryError):
            self.edit(operation="add",revision=None,key="x",reading="y")
        self.assertEqual(list(outside.iterdir()),[])

    def test_empty_values_compatible_but_empty_key_rejected(self):
        self.assertEqual(decode_entries(b'{"word":""}'),{"word":""})
        for raw in (b'{"":"x"}',b'{"x":2}',b'[]',b'{"x":"\\ud800"}',b'{"x":1,"x":2}'):
            with self.subTest(raw=raw), self.assertRaises(DictionaryError):
                decode_entries(raw)

    def test_bounded_expansion_and_snapshot_swap(self):
        manager=DictionaryManager(self.root)
        manager.install({"A":"B"*1024,"B":"C"*1024})
        self.assertEqual(manager.process_result("A"),("A",True))
        manager.install({"A":"normal"})
        self.assertEqual(manager.process_result("A"),("normal",False))

    def test_search_pagination_and_invalid_operations(self):
        self.put("personal/personal.json", {f"term{i:03}":f"read{i}" for i in range(105)})
        snap = self.snapshot()
        self.assertEqual(snap.list_rows("personal","TERM",1)["count"],105)
        self.assertEqual(len(snap.list_rows("personal","TERM",3)["rows"]),5)
        self.assertEqual(snap.list_rows("personal","read104",1)["count"],1)
        with self.assertRaises(DictionaryError):
            self.edit(operation=[],revision=None)
        with self.assertRaises(DictionaryError):
            self.edit(operation="add",revision=None,key="x",reading="y")


class DictionaryWebTests(unittest.TestCase):
    def setUp(self):
        from webui import app as web
        from webui.public_control import PublicControl
        self.web=web
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        dictionary_root=self.root/"dictionaries"
        for name, entries in (("common/common.json",{"OBS":"default"}),
                              ("game/minecraft/dictionary.json",{"MC":"game"})):
            path=dictionary_root/name
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(json.dumps(entries))
        self.cfg={"game_dictionary":"minecraft","tts":{"backend":"voicevox"},
                  "voices":{"default":{"backend":"voicevox","speaker":8}}}
        self.control=PublicControl(self.root)
        self.control._dictionary=DictionaryManager(dictionary_root)
        self.control._dictionary.load("minecraft")
        self.control._phase="running"
        self.enterContext(patch.object(web,"DICTIONARIES_ROOT",dictionary_root))
        self.enterContext(patch.object(web,"control",self.control))
        self.enterContext(patch.object(web,"load_config",return_value=self.cfg))
        self.client=web.app.test_client()
        self.base="http://127.0.0.1:17564"
        self.headers={"Origin":self.base,"X-AVB-CSRF":web.CONTROL_CSRF}

    def api(self, **body):
        return self.client.post("/api/dictionary",base_url=self.base,headers=self.headers,json=body)

    def test_list_edit_preview_live_and_invalid_reload(self):
        result=self.api(action="list", group="personal",page=1).json
        self.assertEqual(result["count"],0)
        response=self.api(action="edit",operation="add",revision=None,key="OBS",reading="new")
        self.assertEqual(response.status_code,200,response.json)
        self.assertEqual(response.json["applied"],"live")
        self.assertEqual(self.control._dictionary.process("OBS"),"new")
        preview=self.api(action="preview",text="OBS").json
        self.assertTrue(preview["active"])
        self.assertEqual(preview["text"],"new")
        self.assertEqual(preview["voice"]["speaker"],8)
        (self.root/"dictionaries/personal/bad.json").write_text("not json")
        self.assertEqual(self.api(action="reload").status_code,400)
        self.assertEqual(self.api(action="preview",text="OBS").json["text"],"new")

    def test_csrf_readonly_and_json_type(self):
        response=self.client.post("/api/dictionary",base_url=self.base,headers={"Origin":self.base},json={"action":"list","group":"personal"})
        self.assertEqual(response.status_code,403)
        self.assertEqual(self.api(action="edit",operation="delete",source="common/common.json",before="OBS",revision=None,confirm=True).status_code,400)
        self.assertEqual(self.api(action="list",group=[],page=1).status_code,400)
        self.assertEqual(self.api(action="preview",text="a"*201).status_code,400)

    def test_game_selection_and_immediate_reflection(self):
        with patch.object(self.web,"save_config") as save, patch.object(self.web,"render_index",return_value="ok"):
            response=self.client.post("/save-dictionary-settings",base_url=self.base,headers=self.headers,data={"game_dictionary":""})
        self.assertEqual(response.status_code,200)
        save.assert_called_once()
        self.assertEqual(self.cfg["game_dictionary"],"")
        self.assertEqual(self.control._dictionary.process("MC"),"MC")

    def test_external_or_starting_requires_restart(self):
        self.control._phase="starting"
        self.assertEqual(self.api(action="reload").json["applied"],"restart")
        self.control._phase="idle"
        with patch("webui.public_control.runtime_busy",return_value=True):
            self.assertEqual(self.api(action="reload").json["applied"],"restart")
