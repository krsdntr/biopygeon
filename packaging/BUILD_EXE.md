# Building the Biopygeon Windows Desktop Installer (`.exe`)

Biopygeon v2.0 ships as a lightweight local server + self-contained HTML dashboard launched in a standalone Chrome/Edge app window (`--app=`), so it compiles cleanly without Streamlit bloat.

## Prerequisites
- Python 3.10+
- `pip install pyinstaller`
- [Inno Setup 6](https://jrsoftware.org/isinfo.php) (for the Windows installer)

## Step 1: Build Executable Folder (`dist\Biopygeon\Biopygeon.exe`)
```powershell
cd D:\app\pysearch
pyinstaller packaging\biopygeon.spec --clean --noconfirm
```

## Step 2: Compile Windows Installer (Inno Setup)
Open `packaging\biopygeon.iss` in **Inno Setup Compiler** and click **Build → Compile**, or run:
```powershell
& "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" packaging\biopygeon.iss
```

The installer will be written to `packaging\dist_installer\Biopygeon_v2.0.0_Setup.exe` (installs per-user with no admin rights required).
