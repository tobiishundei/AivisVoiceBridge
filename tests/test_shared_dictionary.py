"""Shared dictionary unit and local Web UI contract tests."""
import io
import json
import tempfile
import unittest
from pathlib import Path

from services.dictionary_store import DictionaryStore, DictionaryError
from services.dictionary_manager import DictionaryManager
from services.shared_dictionary import import_document, make_document

META = dict(name="ゲーム辞書", version="1.0", author="作成者", license="CC0-1.0",
            theme="Minecraft", source="自作")


class SharedDictionaryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "dictionaries"
        self.store = DictionaryStore(self.root)
        for name, entries in (("common/common.json", {"OBS":"common","A":"B","B":"C"}),
                              ("game/minecraft/dictionary.json", {"OBS":"game"}),
                              ("personal/personal.json", {"private":"secret"})):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(entries))
        self.personal = (self.root/"personal/personal.json").read_bytes()

    def snapshot(self):
        return self.store.snapshot("minecraft")

    def mutate(self, **body):
        catalog = self.snapshot().catalog
        catalog.mutate(self.root, {"revision":catalog.revision, **body})
        return self.snapshot()

    def add_pack(self, pack_id, entries):
        doc = make_document(META, entries, pack_id)
        snap = self.snapshot()
        preview = snap.catalog.preview_import(snap, doc)
        snap.catalog.import_pack(self.root, snap, doc, dict(token=preview["token"], confirm=True))
        return self.snapshot()

    def test_order_enable_persistence_and_personal(self):
        self.add_pack("one", {"OBS":"one","private":"override"})
        self.add_pack("two", {"OBS":"two"})
        self.assertEqual(self.snapshot().entries["OBS"],"game")
        self.mutate(operation="enable", id="one", enabled=True)
        self.mutate(operation="enable", id="two", enabled=True)
        self.assertEqual(self.snapshot().entries["OBS"],"two")
        self.assertEqual(self.snapshot().entries["private"],"secret")
        self.mutate(operation="move", id="one", direction="down")
        manager=DictionaryManager(self.root)
        manager.load("minecraft")
        self.assertEqual(manager.process("OBS A private"),"one C secret")
        self.mutate(operation="enable", id="one", enabled=False)
        self.assertEqual(self.snapshot().entries["OBS"],"two")
        self.mutate(operation="delete_pack", id="two", confirm=True)
        self.assertEqual(self.snapshot().entries["OBS"],"game")
        self.assertEqual((self.root/"personal/personal.json").read_bytes(),self.personal)

    def test_import_preview_update_and_stale(self):
        raw=b'{"OBS":"custom","new":"new","private":"secret"}'
        doc=import_document(raw, META)
        snap=self.snapshot()
        preview=snap.catalog.preview_import(snap, doc)
        self.assertEqual(preview["counts"],dict(new=1,same=1,conflict=1))
        snap.catalog.import_pack(self.root,snap,doc,dict(confirm=True,token=preview["token"]))
        snap=self.snapshot()
        old=snap.catalog.revision
        self.mutate(operation="enable",id=doc["id"],enabled=True)
        with self.assertRaises(DictionaryError):
            self.mutate(operation="enable",id=doc["id"],enabled=False,revision=old)
        snap=self.snapshot()
        doc["entries"]={"OBS":"updated"};doc["version"]="2"
        preview=snap.catalog.preview_import(snap,doc)
        self.assertEqual(preview["removed"],2)
        self.assertTrue(preview["update"])
        with self.assertRaises(DictionaryError):
            snap.catalog.import_pack(self.root,snap,doc,dict(confirm=True,token=preview["token"]))
        with self.assertRaises(DictionaryError):
            snap.catalog.import_pack(self.root,snap,doc,dict(confirm=True,update=True,token="stale"))
        snap.catalog.import_pack(self.root,snap,doc,dict(confirm=True,update=True,token=preview["token"]))
        self.assertEqual(self.snapshot().entries["OBS"],"updated")
        self.assertTrue(self.snapshot().catalog.packs[0]["enabled"])
        self.assertTrue((self.root/"shared/.library.json.avb-backup").is_file())

    def test_create_edit_copy_export_and_import(self):
        snap=self.mutate(operation="create",**META)
        pack=snap.catalog.packs[0]["document"]["id"]
        self.mutate(operation="add",id=pack,key="X",reading="y")
        self.mutate(operation="edit",id=pack,before="X",key="Y",reading="z")
        self.mutate(operation="add",id=pack,key="D",reading="")
        snap=self.mutate(operation="delete",id=pack,before="D",confirm=True)
        doc=snap.catalog.find(pack)["document"]
        self.assertEqual(doc["entries"],{"Y":"z"})
        self.assertNotIn("private",doc["entries"])
        self.assertEqual(import_document(json.dumps(doc).encode(),{}),doc)
        snap=self.mutate(operation="copy",id=pack,**META)
        self.assertEqual(len(snap.catalog.packs),2)
        self.assertEqual(snap.catalog.packs[1]["document"]["entries"],{"Y":"z"})
        self.assertFalse(snap.catalog.packs[1]["enabled"])

    def test_reject_bad_input_and_readonly(self):
        for raw in (b'{"a":"x","a":"y"}',b'{"a":3}',b'{"":"x"}',b'{"a":"\\ud800"}',
                    b'[]',b'{"a":"\\n"}',b'{"format":"avb-dictionary","format_version":2,"entries":{}}'):
            with self.subTest(raw=raw), self.assertRaises(DictionaryError):
                import_document(raw,META)
        self.add_pack("readonly",{"X":"y"})
        before=(self.root/"shared/library.json").read_bytes()
        with self.assertRaises(DictionaryError):
            self.mutate(operation="add",id="readonly",key="K",reading="new")
        self.assertEqual((self.root/"shared/library.json").read_bytes(),before)

    def test_symlink_and_invalid_catalog_preserve_personal(self):
        target=self.root.parent/"external"
        target.mkdir()
        (self.root/"shared").symlink_to(target)
        snap=self.snapshot()
        self.assertTrue(snap.errors)
        with self.assertRaises(DictionaryError):
            snap.catalog.mutate(self.root,dict(operation="create",revision=None,**META))
        self.assertFalse(list(target.iterdir()))
        (self.root/"shared").unlink()
        self.add_pack("one",{"X":"y"})
        (self.root/"shared/library.json").write_text("bad")
        snap=self.snapshot()
        self.assertTrue(snap.errors)
        self.assertEqual(snap.entries["private"],"secret")
        self.assertEqual((self.root/"personal/personal.json").read_bytes(),self.personal)


class SharedWebTests(unittest.TestCase):
    # Reuse the existing fixed-context Web UI fixture without inheriting its tests.
    from tests.test_dictionary import DictionaryWebTests
    setUp = DictionaryWebTests.setUp
    api = DictionaryWebTests.api

    def test_import_edit_enable_export_live(self):
        def upload(action, **extra):
            return self.client.post("/api/dictionary/shared/import",base_url=self.base,
                                    headers=self.headers,data={**META,"action":action,
                                    "file":(io.BytesIO(b'{"OBS":"shared"}'),"game.json"),**extra})
        preview=upload("preview")
        self.assertEqual(preview.status_code,200,preview.json)
        self.assertEqual(preview.json["counts"]["conflict"],1)
        self.assertEqual(upload("import", token="bad",confirm="true").status_code,400)
        added=upload("import",token=preview.json["token"],confirm="true")
        self.assertEqual(added.status_code,200,added.json)
        state=self.api(action="shared-status").json
        p=state["packs"][0]
        self.assertFalse(p["enabled"])
        self.assertEqual(self.api(action="shared-edit",operation="enable",id=p["id"],
                                  enabled=True,revision=state["revision"]).status_code,200)
        self.assertEqual(self.control._dictionary.process("OBS"),"shared")
        self.assertEqual(self.api(action="edit",operation="add",revision=None,
                                  key="OBS",reading="personal").status_code,200)
        self.assertEqual(self.control._dictionary.process("OBS"),"personal")
        state=self.api(action="shared-status").json
        exported=self.api(action="shared-export",id=p["id"],revision=state["revision"]).json
        self.assertEqual(json.loads(exported["json_text"])["entries"],{"OBS":"shared"})
        self.assertEqual(self.api(action="shared-rows",id=p["id"]).json["rows"][0]["effective_source"],"personal/personal.json")
        no_csrf=self.client.post("/api/dictionary/shared/import",base_url=self.base,headers={"Origin":self.base})
        self.assertEqual(no_csrf.status_code,403)
