import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from noor import Store

class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'data.json'; self.store=Store(self.path)
    def test_persistence(self):
        self.store.add('note','Réviser les torseurs')
        loaded=Store(self.path)
        self.assertEqual(loaded.search('TORSEURS')[0]['text'],'Réviser les torseurs')
    def test_task_completion(self):
        task=self.store.add('task','Read chapter 2')
        self.assertEqual(len(self.store.search(pending=True)),1)
        self.store.complete(task['id'])
        self.assertEqual(Store(self.path).search(pending=True),[])
    def test_ids(self):
        self.store.add('note','One')
        self.assertEqual(Store(self.path).add('task','Two')['id'],2)
    def test_invalid(self):
        with self.assertRaises(ValueError): self.store.add('note','  ')
        with self.assertRaises(ValueError): self.store.complete(999)
