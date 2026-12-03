"""Identity shared by the application, installer and release signer."""
import os
from pathlib import Path

NAME = "Яйцегейт"
APP_ID = "Yaytsegate"
EXECUTABLE = APP_ID + ".exe"
STATE_FILE = "installation.json"
VERSION = "1.8.15"
REPOSITORY = "jabailyushka-alt/yaytsegate"
INSTALLER = "YaytsegateSetup.exe"
UPDATE_PUBLIC_KEY = "2dab97aeb59203d31c924a31bf800433573c3557e6231fe0c9780a0934705214"


def data_dir():
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / APP_ID
