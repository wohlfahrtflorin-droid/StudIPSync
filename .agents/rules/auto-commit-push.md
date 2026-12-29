---
trigger: always_on
description: Commit and push StudIPSync changes after every completed query/session, respecting auto-release and secret guardrails.
---

# StudIPSync: Automatisches Committen & Pushen

Nach jeder abgeschlossenen Query bzw. Session mit Dateiänderungen im Repository (`git status --porcelain` nicht leer):

1. Bei Änderungen an Python-Code zuerst `.\.venv\Scripts\python.exe -m pytest -q` ausführen, da jeder Push auf `main` automatisch ein neues Windows-Release (`v1.x`) über `.github/workflows/release-windows.yml` auslöst.
2. Mit `git status` prüfen und nur relevante Projektdateien stagen (`git add`) — niemals `.env`, `credentials.json`, `token.json`, `sync_state.json`, `sync.log`, `temp/`, `dist/` oder `.wrangler/` committen.
3. Kurzen, aussagekräftigen Commit im Repo-Stil erstellen (`git commit -m "..."`) und direkt auf `main` pushen (`git push`).
4. Commit-Hash, Branch und (falls ausgelöst) den GitHub-Actions-Release-Run kurz in der Antwort bestätigen.

Bei reinen Fragen oder Vorschlägen ohne Dateiänderungen keinen leeren Commit erzeugen.
