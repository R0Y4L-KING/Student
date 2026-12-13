# Student Bot

User link bhejta hai → bot usko **@Nick_Bypass_Bot** ko bhejta hai (Telethon user session se)
→ target bot jo file bhejta hai woh user ko deliver hoti hai
→ `AUTO_DELETE` seconds baad bot ka message aur user ka message dono delete ho jaate hain.

## Features

- Force-join check (`FSUB_CHANNELS`)
- Link → target bot → file delivery (photo / video / audio / voice / document auto-detect)
- Auto-delete: delivered file + user ka original message
- `/status` — session aur target bot ki health (owner only)
- `/id` — apni user id

## Env vars

| Var | Zaroori | Default | Matlab |
|---|---|---|---|
| `BOT_TOKEN` | ✅ | — | @BotFather se bot token |
| `API_ID` | ✅ | — | my.telegram.org se |
| `API_HASH` | ✅ | — | my.telegram.org se |
| `SESSION_STR` | ✅ | — | Telethon StringSession (user account) |
| `TARGET_BOT` | | `@Nick_Bypass_Bot` | jis bot se file aayegi |
| `FSUB_CHANNELS` | | `@ModAppsKing,@EduAppsKing` | force-join channels, comma se alag |
| `AUTO_DELETE` | | `60` | delete delay (seconds), `0` = off |
| `WAIT_TIMEOUT` | | `180` | target bot ka reply kitni der tak wait kare |
| `OWNER_ID` | | — | numeric user id, `/status` ke liye |
| `START_TEXT` | | built-in | `/start` ka message (HTML allowed) |

## Deploy (Render)

1. Repo ko Render pe connect karo — `render.yaml` khud pick ho jayega.
2. Upar wali keys ko Render ke **Environment** me daalo.
3. `SESSION_STR` ke liye local machine pe:

```bash
pip install telethon
python - <<'PY'
from telethon.sync import TelegramClient
from telethon.sessions import StringSession
api_id = int(input("API_ID: "))
api_hash = input("API_HASH: ")
with TelegramClient(StringSession(), api_id, api_hash) as c:
    print(c.session.save())
PY
```

## Note

Bot ko dono force-join channels me **admin** banana zaroori hai, warna member check fail hoga.
