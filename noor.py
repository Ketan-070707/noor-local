"""Offline study assistant prototype: local notes and tasks, no AI API."""
import argparse
import json
from pathlib import Path
from datetime import datetime, timezone


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.data = json.loads(self.path.read_text(encoding='utf-8')) if self.path.exists() else {'next_id':1,'items':[]}
        if not isinstance(self.data, dict) or not isinstance(self.data.get('items'), list) or not isinstance(self.data.get('next_id'), int):
            raise ValueError('Invalid data store')

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name+'.tmp')
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2),encoding='utf-8')
        tmp.replace(self.path)

    def add(self, kind, text):
        text = text.strip()
        if kind not in ('note','task') or not text:
            raise ValueError('Provide a note or task with nonempty text')
        item = {'id':self.data['next_id'],'kind':kind,'text':text,'done':False,'created_at':datetime.now(timezone.utc).isoformat()}
        self.data['next_id'] += 1
        self.data['items'].append(item); self.save()
        return item

    def complete(self, item_id):
        for item in self.data['items']:
            if item['id'] == item_id and item['kind'] == 'task':
                item['done'] = True; self.save(); return item
        raise ValueError('Task not found')

    def search(self, query='', kind=None, pending=False):
        return [i for i in self.data['items'] if query.casefold() in i['text'].casefold()
                and (kind is None or i['kind']==kind)
                and (not pending or (i['kind']=='task' and not i['done']))]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--data',type=Path,default=Path.home()/'.noor-study'/'data.json')
    s = p.add_subparsers(dest='command',required=True)
    for kind in ('note','task'):
        add = s.add_parser(kind); add.add_argument('text')
    done = s.add_parser('done'); done.add_argument('id',type=int)
    ls = s.add_parser('list'); ls.add_argument('--kind',choices=['note','task']); ls.add_argument('--pending',action='store_true')
    search = s.add_parser('search'); search.add_argument('query')
    args = p.parse_args()
    try:
        store=Store(args.data)
        if args.command in ('note','task'): print(json.dumps(store.add(args.command,args.text),ensure_ascii=False))
        elif args.command=='done': print(json.dumps(store.complete(args.id),ensure_ascii=False))
        else:
            results=store.search(args.query if args.command=='search' else '',getattr(args,'kind',None),getattr(args,'pending',False))
            for item in results:
                flag = ('[x]' if item['done'] else '[ ]') if item['kind']=='task' else '[note]'
                print(f"{item['id']:>3} {flag} {item['text']}")
    except (ValueError, OSError, KeyError) as exc:
        p.error(str(exc))


if __name__=='__main__':
    main()
