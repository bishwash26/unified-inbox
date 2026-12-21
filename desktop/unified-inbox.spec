# PyInstaller build for the desktop app:  pyinstaller --noconfirm desktop/unified-inbox.spec
# macOS: dist/Unified Inbox.app   Windows: dist/UnifiedInbox.exe   Linux: dist/unified-inbox
import os
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = os.path.dirname(SPECPATH)  # noqa: F821 - defined by PyInstaller
MAC, WIN = sys.platform == "darwin", sys.platform.startswith("win")

hidden = (collect_submodules("uvicorn") + collect_submodules("keyring.backends") + collect_submodules("phonenumbers")
          + collect_submodules("app") + ["app.agent_openai", "multipart", "python_multipart"])
datas = [(os.path.join(ROOT, "app", "templates"), "app/templates"),
         (os.path.join(ROOT, "app", "static"), "app/static")] + collect_data_files("phonenumbers")

a = Analysis(  # noqa: F821
    [os.path.join(ROOT, "desktop", "launch.py")],
    pathex=[ROOT],
    datas=datas,
    hiddenimports=hidden,
    excludes=["psycopg", "tkinter", "pytest"],
)
pyz = PYZ(a.pure)  # noqa: F821

if MAC:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Unified Inbox", console=False)  # noqa: F821
    coll = COLLECT(exe, a.binaries, a.datas, name="Unified Inbox")  # noqa: F821
    app = BUNDLE(coll, name="Unified Inbox.app", bundle_identifier="io.github.bishwash26.unifiedinbox",  # noqa: F821
                 info_plist={"CFBundleShortVersionString": os.getenv("APP_VERSION", "0.1.0").lstrip("v"),
                             "NSHighResolutionCapable": True})
else:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [],  # noqa: F821
              name="UnifiedInbox" if WIN else "unified-inbox",
              console=not WIN)  # Linux keeps a terminal: it may fall back to the browser and print the address
