# Noor Local Study Assistant

An offline command-line prototype of a personal study assistant. It stores notes and tasks locally with persistent IDs, case-insensitive search and task completion.

## Run

Python 3.10+; no external dependencies or API keys.

```bash
python noor.py note "Review flight mechanics"
python noor.py task "Finish linear algebra exercises"
python noor.py list --pending
python noor.py search "flight"
python noor.py done 2
python -m unittest discover -s tests -v
```

For a separate demo database use `python noor.py --data demo.json note "Test"`. The default database is in ~/.noor-study/data.json. Data is plain JSON, not encrypted. Concurrent processes are not supported.

## Scope and roadmap

This is a local-memory and task-management prototype, not the full Noor desktop assistant. It does not contain an LLM, voice recognition, a graphical interface, screen reading or computer-control features.

The prototype was generated with AI assistance based on the user's Noor project concept, not copied from an existing implementation. Future extensions include a desktop interface and an optional AI provider with permission-controlled actions.
