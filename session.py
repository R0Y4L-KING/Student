"""
Session string generator (Termux / any terminal)

Chalao:
    pkg install python -y
    pip install telethon
    python session.py

Device ka naam "Student" set hai.
"""

from telethon import TelegramClient
from telethon.sessions import StringSession

API_ID = int(input("API_ID: ").strip())
API_HASH = input("API_HASH: ").strip()
PHONE = input("Phone (+91...): ").strip()

client = TelegramClient(
    StringSession(),
    API_ID,
    API_HASH,
    device_model="Student",
    system_version="1.0",
    app_version="1.0",
    lang_code="en",
)

with client:
    client.start(phone=PHONE)
    me = client.get_me()
    print("\nLogin ho gaya:", me.first_name, "|", me.id)
    print("\n--- SESSION_STR (yeh copy karo) ---\n")
    print(client.session.save())
    print("\n--- END ---")
    print("\nIsko Render ke SESSION_STR me daalo. Kisi ke saath share mat karo.")
