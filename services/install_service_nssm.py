"""
DHANEYBOT — NSSM Service Installer (Fixed)
Fix: Uses batch file wrappers to pass API keys reliably to services.
The previous version had a bug where env vars overwrote each other.

USAGE (as Administrator):
  python install_service_nssm.py install
  python install_service_nssm.py status
  python install_service_nssm.py stop
  python install_service_nssm.py start
  python install_service_nssm.py restart
  python install_service_nssm.py remove
"""

import os, sys, subprocess, time

# ================================================================
#  YOUR API KEYS — fill these in
# ================================================================
ENV_VARS = {
    "DHAN_CLIENT_ID":    "YOUR_DHAN_CLIENT_ID",
    "DHAN_ACCESS_TOKEN": "YOUR_DHAN_ACCESS_TOKEN",
    "BROKER_PAPER":      "true",
    "ANTHROPIC_API_KEY": "YOUR_ANTHROPIC_KEY",
    "PYTHONIOENCODING":  "utf-8",
}
# ================================================================

BASE_DIR        = r"c:\trading_agent"
PYTHON_EXE      = sys.executable
NSSM            = os.path.join(BASE_DIR, "nssm.exe")
AGENT_SCRIPT    = os.path.join(BASE_DIR, "trader_v4.py")
WATCHDOG_SCRIPT = os.path.join(BASE_DIR, "watchdog_ntfy.py")
AGENT_BAT       = os.path.join(BASE_DIR, "run_agent.bat")
WATCHDOG_BAT    = os.path.join(BASE_DIR, "run_watchdog.bat")
AGENT_SVC       = "DhaneyBotAgent"
WATCHDOG_SVC    = "DhaneyBotWatchdog"
AGENT_LOG       = os.path.join(BASE_DIR, "dhaneybot.log")
WATCHDOG_LOG    = os.path.join(BASE_DIR, "watchdog.log")


def check_admin():
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def check_nssm():
    if not os.path.exists(NSSM):
        print()
        print("  ERROR: nssm.exe not found in c:\\trading_agent")
        print("  Download from nssm.cc/download (use win64 folder)")
        sys.exit(1)
    print("  [OK] nssm.exe found")


def check_keys():
    missing = [k for k, v in ENV_VARS.items() if "YOUR_" in v]
    if missing:
        print()
        print("  API keys not filled in:")
        for m in missing:
            print(f"    {m}")
        print()
        print("  Open this file in Notepad and paste your real keys.")
        sys.exit(1)


def check_files():
    missing = []
    for f in [AGENT_SCRIPT, WATCHDOG_SCRIPT]:
        if not os.path.exists(f):
            missing.append(os.path.basename(f))
    if missing:
        print()
        print("  Missing files:")
        for m in missing:
            print(f"    c:\\trading_agent\\{m}")
        sys.exit(1)


def create_bat_wrappers():
    """
    Create batch files that set ALL env vars then run Python.
    This fixes the bug where NSSM AppEnvironmentExtra calls
    overwrote each other when called in a loop.
    All keys are written into the batch file in one go.
    """
    set_lines = "\n".join([f"set {k}={v}" for k, v in ENV_VARS.items()])

    agent_bat = f"""@echo off
cd /d "{BASE_DIR}"
{set_lines}
"{PYTHON_EXE}" "{AGENT_SCRIPT}"
"""
    watchdog_bat = f"""@echo off
cd /d "{BASE_DIR}"
{set_lines}
"{PYTHON_EXE}" "{WATCHDOG_SCRIPT}"
"""
    with open(AGENT_BAT, "w") as f:
        f.write(agent_bat)
    with open(WATCHDOG_BAT, "w") as f:
        f.write(watchdog_bat)

    # Verify keys actually made it into the file
    with open(AGENT_BAT, "r") as f:
        content = f.read()
    key = ENV_VARS.get("DHAN_CLIENT_ID", "")
    if key and key in content:
        print("  [OK] Batch wrappers created — API keys verified inside")
    else:
        print("  [WARN] Batch files created but could not verify keys")


def nssm(args):
    r = subprocess.run([NSSM] + args, capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def remove_if_exists(name):
    _, out = nssm(["status", name])
    if "SERVICE" in out and "does not exist" not in out.lower():
        print(f"  Removing old {name}...")
        nssm(["stop",   name])
        time.sleep(2)
        nssm(["remove", name, "confirm"])
        time.sleep(2)


def install_one(svc, bat, log, display, desc):
    remove_if_exists(svc)
    # NSSM runs cmd.exe /c bat_file — cmd.exe handles the SET commands
    code, out = nssm(["install", svc, "cmd.exe", f"/c \"{bat}\""])
    if code != 0:
        print(f"  [ERROR] {svc}: {out.strip()[:100]}")
        return False
    nssm(["set", svc, "AppDirectory",   BASE_DIR])
    nssm(["set", svc, "AppStdout",      log])
    nssm(["set", svc, "AppStderr",      log])
    nssm(["set", svc, "AppStdoutCreationDisposition", "4"])
    nssm(["set", svc, "AppStderrCreationDisposition", "4"])
    nssm(["set", svc, "AppRotateFiles", "1"])
    nssm(["set", svc, "AppRotateBytes", "10485760"])
    nssm(["set", svc, "DisplayName",    display])
    nssm(["set", svc, "Description",    desc])
    nssm(["set", svc, "Start",          "SERVICE_AUTO_START"])
    nssm(["set", svc, "AppRestartDelay","15000"])
    nssm(["set", svc, "AppExit",        "Default", "Restart"])
    print(f"  [OK] {svc} installed")
    return True


def install():
    print()
    print("=" * 56)
    print("  DHANEYBOT — NSSM Service Installer (Fixed)")
    print("=" * 56)

    if not check_admin():
        print("\n  ERROR: Run as Administrator!")
        sys.exit(1)

    check_nssm()
    check_keys()
    check_files()
    create_bat_wrappers()

    ok1 = install_one(
        AGENT_SVC, AGENT_BAT, AGENT_LOG,
        "DhaneyBot Trading Agent",
        "DhaneyBot AI Trading Agent v4"
    )
    ok2 = install_one(
        WATCHDOG_SVC, WATCHDOG_BAT, WATCHDOG_LOG,
        "DhaneyBot Watchdog",
        "DhaneyBot Watchdog - ntfy phone alerts"
    )

    if not (ok1 and ok2):
        print("\n  Installation incomplete — check errors above.")
        return

    print("\n  Starting services...")
    time.sleep(2)
    for svc, label in [(AGENT_SVC,"Agent"),(WATCHDOG_SVC,"Watchdog")]:
        code, out = nssm(["start", svc])
        print(f"  [{'OK' if code==0 else 'WARN'}] {label}")

    time.sleep(6)
    print("\n  Verifying...")
    ok = 0
    for svc, label in [(AGENT_SVC,"Agent"),(WATCHDOG_SVC,"Watchdog")]:
        _, out = nssm(["status", svc])
        running = "SERVICE_RUNNING" in out
        print(f"  {label:<12} {'RUNNING' if running else 'NOT RUNNING'}")
        if running: ok += 1

    print()
    print("=" * 56)
    if ok == 2:
        print("  BOTH SERVICES RUNNING")
        print("  Check your phone for ntfy notification.")
    else:
        print("  Check logs:")
        print(f"    type {AGENT_LOG}")
    print("=" * 56)
    print()


def start():
    for svc, label in [(AGENT_SVC,"Agent"),(WATCHDOG_SVC,"Watchdog")]:
        code, _ = nssm(["start", svc])
        print(f"  [{'OK' if code==0 else 'WARN'}] {label}")


def stop():
    print("  Stopping...")
    for svc, label in [(WATCHDOG_SVC,"Watchdog"),(AGENT_SVC,"Agent")]:
        code, _ = nssm(["stop", svc])
        print(f"  [{'OK' if code==0 else 'INFO'}] {label} stopped")


def restart():
    stop(); time.sleep(3)
    print("  Restarting..."); start()


def remove():
    print("  Removing services...")
    for svc, label in [(WATCHDOG_SVC,"Watchdog"),(AGENT_SVC,"Agent")]:
        nssm(["stop", svc]); time.sleep(1)
        code, _ = nssm(["remove", svc, "confirm"])
        print(f"  [{'OK' if code==0 else 'INFO'}] {label} removed")


def status():
    print()
    print("=" * 56)
    print("  DHANEYBOT Service Status")
    print("=" * 56)
    for svc, label in [(AGENT_SVC,"Trading Agent"),(WATCHDOG_SVC,"Watchdog")]:
        _, out = nssm(["status", svc])
        out = out.strip()
        if   "SERVICE_RUNNING" in out: state = "RUNNING"
        elif "SERVICE_STOPPED" in out: state = "STOPPED"
        elif "SERVICE_PAUSED"  in out: state = "PAUSED — check log"
        elif "does not exist"  in out.lower(): state = "NOT INSTALLED"
        else: state = out[:40] if out else "UNKNOWN"
        print(f"  {label:<22} {state}")
    print("-" * 56)
    print("  Log files:")
    for fname, label in [("dhaneybot.log","Agent log"),
                         ("watchdog.log","Watchdog log")]:
        fpath = os.path.join(BASE_DIR, fname)
        if os.path.exists(fpath):
            size    = os.path.getsize(fpath) // 1024
            age_min = (time.time() - os.path.getmtime(fpath)) / 60
            print(f"  {label:<18} {size}KB  updated {age_min:.0f} min ago  "
                  f"[{'OK' if age_min<20 else 'STALE'}]")
        else:
            print(f"  {label:<18} not created yet")
    print("-" * 56)
    print("  Batch files (hold your API keys):")
    for fname in ["run_agent.bat","run_watchdog.bat"]:
        fpath = os.path.join(BASE_DIR, fname)
        print(f"  {fname:<26} {'found' if os.path.exists(fpath) else 'MISSING'}")
    print("=" * 56)
    print()


if __name__ == "__main__":
    cmd = sys.argv[1].lower() if len(sys.argv) > 1 else "help"
    if   cmd == "install": install()
    elif cmd == "start":
        if not check_admin(): print("Run as Administrator")
        else: start()
    elif cmd == "stop":
        if not check_admin(): print("Run as Administrator")
        else: stop()
    elif cmd == "restart":
        if not check_admin(): print("Run as Administrator")
        else: restart()
    elif cmd == "remove":
        if not check_admin(): print("Run as Administrator")
        else: remove()
    elif cmd == "status": status()
    else:
        print("Usage: python install_service_nssm.py [install|status|stop|start|restart|remove]")
