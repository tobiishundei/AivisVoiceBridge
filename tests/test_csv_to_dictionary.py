"""Standard-library tests for CSV conversion and the existing JSON importer."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from services.dictionary_store import DictionaryError, DictionaryStore
from services.shared_dictionary import import_document
from tools import csv_to_dictionary as converter


class CSVToDictionaryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.input = self.root / "input.csv"
        self.output = self.root / "output.json"

    def csv(self, content, encoding="utf-8"):
        self.input.write_bytes(content.encode(encoding))
        return self.input

    def test_japanese_bom_crlf_order_and_quotes(self):
        path = self.csv('変換前,読み方\r\n"語,句","よみ""かた"\r\nB,C\r\nA,B\r\n,\r\n', "utf-8-sig")
        entries = converter.read_csv(path)
        self.assertEqual(list(entries.items()), [('語,句', 'よみ"かた'), ("B","C"),("A","B")])
        raw = converter.convert(entries)
        doc = import_document(raw, dict(name="fixture", version="1", author="", license=""))
        self.assertEqual(list(doc["entries"].items()), list(entries.items()))

    def test_stable_id_update_and_priority(self):
        root = self.root / "dictionaries"
        (root/"common").mkdir(parents=True)
        (root/"common/common.json").write_text('{"AVB":"common"}')
        (root/"personal").mkdir()
        (root/"personal/personal.json").write_text('{"AVB":"personal"}')
        store = DictionaryStore(root)
        entries = converter.read_csv(self.csv("key,reading\nAVB,shared\nX,one\n"))
        doc = import_document(converter.convert(entries, pack_id="fixture-game", name="fixture", version="1"), {})
        snap = store.snapshot("")
        preview = snap.catalog.preview_import(snap, doc)
        snap.catalog.import_pack(root,snap,doc,dict(token=preview["token"],confirm=True))
        snap = store.snapshot("")
        self.assertFalse(snap.catalog.packs[0]["enabled"])
        snap.catalog.mutate(root,dict(operation="enable",id="fixture-game",enabled=True,revision=snap.catalog.revision))
        update = import_document(converter.convert({"AVB":"new", "X":"two"},pack_id="fixture-game",name="fixture",version="2"),{})
        snap=store.snapshot("")
        preview=snap.catalog.preview_import(snap,update)
        self.assertTrue(preview["update"])
        snap.catalog.import_pack(root,snap,update,dict(token=preview["token"],confirm=True,update=True))
        self.assertEqual(store.snapshot("").entries["AVB"],"personal")
        self.assertEqual(store.snapshot("").entries["X"],"two")
        self.assertEqual(len(store.snapshot("").catalog.packs),1)

    def test_duplicates_and_malformed_rows(self):
        for raw in ("key,reading\nA,x\nA,x\n","key,reading\nA,x,y\n","key,reading\nA\n",
                    "word,reading\nA,x\n","key,reading\n,x\n","key,reading\n",
                    'key,reading\n"A,x\n','key,reading\nA,"a\nb"\n'):
            with self.subTest(raw=raw), self.assertRaises(DictionaryError):
                converter.read_csv(self.csv(raw))

    def test_invalid_utf8_and_control_chars(self):
        self.input.write_bytes(b"key,reading\nX,\xff\n")
        with self.assertRaises(DictionaryError):
            converter.read_csv(self.input)
        with self.assertRaises(DictionaryError):
            converter.read_csv(self.csv("key,reading\nA,x\x00\n"))

    def test_empty_reading_is_explicit(self):
        self.csv("key,reading\nA,\n")
        with self.assertRaises(DictionaryError):
            converter.read_csv(self.input)
        self.assertEqual(converter.read_csv(self.input,allow_empty_reading=True),{"A":""})

    def test_limits(self):
        for text in ("key,reading\n"+"x"*257+",a\n","key,reading\na,"+"x"*1025+"\n"):
            with self.assertRaises(DictionaryError):
                converter.read_csv(self.csv(text))
        with patch.object(converter,"MAX_FILE_ENTRIES",1), self.assertRaises(DictionaryError):
            converter.read_csv(self.csv("key,reading\nA,a\nB,b\n"))
        with patch.object(converter,"MAX_FILE_BYTES",8), self.assertRaises(DictionaryError):
            converter.read_csv(self.input)

    def test_no_partial_output_or_overwrite(self):
        self.csv("key,reading\nA,a\n")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(converter.main([str(self.input),str(self.output)]),0)
            self.assertEqual(converter.main([str(self.input),str(self.output)]),1)
        self.assertEqual(json.loads(self.output.read_bytes()),{"A":"a"})
        self.assertEqual(self.output.stat().st_mode & 0o777,0o600)
        self.assertFalse(list(self.root.glob(".avb-csv-*")))
        bad=self.root/"bad.json"
        self.csv("key,reading\nA,a\nA,b\n")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(converter.main([str(self.input),str(bad)]),1)
        self.assertFalse(bad.exists())

    def test_check_and_metadata(self):
        self.csv("key,reading\nA,a\n")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(converter.main([str(self.input),"--check"]),0)
        self.assertFalse(self.output.exists())
        for kw in (dict(name="no-id"),dict(pack_id="../bad",name="pack",version="1"),
                   dict(pack_id="valid",name="pack"),dict(pack_id="valid",name="",version="1")):
            with self.subTest(kw=kw), self.assertRaises(DictionaryError):
                converter.convert({"A":"a"},**kw)

    def test_never_writes_managed_folder_or_link(self):
        managed=self.root/"dictionaries";managed.mkdir()
        with patch.object(converter,"ROOT",self.root), self.assertRaises(DictionaryError):
            converter.write_new(managed/"new.json",b"{}")
        target=self.root/"existing";target.write_text("keep")
        self.output.symlink_to(target)
        with self.assertRaises(DictionaryError):
            converter.write_new(self.output,b"{}")
        self.assertEqual(target.read_text(),"keep")


if __name__ == "__main__":
    unittest.main()
