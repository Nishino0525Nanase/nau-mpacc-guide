#!/usr/bin/env python3
"""Black-box checks on an already installed release APK, in an isolated emulator.

Run from the repo root after setting the same offline proxy as smoke-test.sh:
    python3 android/release-interactions.py core
    python3 android/release-interactions.py extra
    python3 android/release-interactions.py contacts
    python3 android/release-interactions.py documents

Each run starts a fresh activity. No WebView debugging, APK changes or pm clear.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import time
import xml.etree.ElementTree as ET

APP = "cn.nau.mpacc.guide"
OUT = Path("android/artifacts/smoke")
ADB = os.environ.get("ADB", "adb")
FIRST = json.loads(Path("dist/data/site-data.json").read_bytes())["mentors"][0]["name"]


def adb(*args, timeout=15):
    return subprocess.check_output([ADB, *map(str, args)], timeout=timeout)


def shell(*args, timeout=15):
    return adb("shell", *args, timeout=timeout).decode("utf-8", "replace").strip()


def capture(path):
    data = adb("exec-out", "screencap", "-p", timeout=25)
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise RuntimeError("Invalid screencap")
    path.write_bytes(data)


def tap(box):
    left, top, right, bottom = box
    shell("input", "tap", (left + right) // 2, (top + bottom) // 2)


def back():
    shell("input", "keyevent", "KEYCODE_BACK")


def bounds(n, size):
    values = list(map(int, re.findall(r"-?\d+", n.get("bounds", ""))))
    if len(values) == 4:
        l, t, r, b = values
        l, t, r, b = max(0, l), max(0, t), min(size[0], r), min(size[1], b)
        if r > l and b > t:
            return l, t, r, b


def text(n):
    return "".join((n.get("text", "") + n.get("content-desc", "")).split())


class Screen:
    def __init__(self, xml, size):
        self.xml = xml
        self.nodes = [(n, bounds(n, size)) for n in ET.fromstring(xml).iter("node")]
        self.nodes = [(n, box) for n, box in self.nodes if box]
        self.app = [(n, box) for n, box in self.nodes if n.get("package") == APP]
        self.web = next((box for n, box in self.app if n.get("class") == "android.webkit.WebView"),
                        (0, 0, *size))

    def find(self, *parts, body=False, exact=False):
        # Mobile WebView can expose nodes underneath the fixed header and bottom tabs.
        _, top, _, bottom = self.web
        for n, box in self.app:
            label = text(n)
            if not all(part in label for part in parts) or (exact and parts[0] != label):
                continue
            if body:
                center = (box[1] + box[3]) / 2
                if not .13 < (center - top) / (bottom - top) < .84:
                    continue
            return box

    def offline(self):
        return self.find("内置资料", "1.0.7")

    def swipe(self, reverse=False):
        left, top, right, bottom = self.web
        x = (left + right) // 2
        start, end = (top + int((bottom - top) * f) for f in (.69, .44))
        if reverse:
            start, end = end, start
        shell("input", "swipe", x, start, x, end, 520)


class Session:
    def __init__(self, mode):
        self.mode = mode
        self.launcher_errors = 0
        self.starts = 0
        self.remote = f"/sdcard/nau-release-{os.getpid()}.xml"
        self.last = None
        self.size = tuple(map(int, re.findall(r"(\d+)x(\d+)", shell("wm", "size"))[-1]))

    def dump(self):
        # Remove stale output before each attempt, even after a timed-out dump.
        shell("rm", "-f", self.remote)
        shell("uiautomator", "dump", self.remote, timeout=25)
        xml = adb("exec-out", "cat", self.remote)
        screen = Screen(xml, self.size)
        self.last = screen
        # Only dismiss the unrelated Pixel Launcher ANR on the disposable emulator.
        if any(n.get("resource-id") == "android:id/alertTitle" and
               n.get("text") == "Pixel Launcher isn't responding" for n, _ in screen.nodes):
            close = next((box for n, box in screen.nodes if n.get("package") == "android"
                          and n.get("resource-id") == "android:id/aerr_close"
                          and n.get("text") == "Close app" and n.get("clickable") == "true"), None)
            if close and self.launcher_errors < 3:
                self.launcher_errors += 1
                self.proof(f"launcher-{self.launcher_errors}")
                tap(close)
            return None
        return screen

    def proof(self, name):
        stem = OUT / f"{self.mode}-{name}"
        if self.last:
            stem.with_suffix(".xml").write_bytes(self.last.xml)
        capture(stem.with_suffix(".png"))
        print(f"Recorded {stem.name}", flush=True)

    def wait(self, stage, test, timeout=45, scroll=0):
        print(f"Waiting for {stage}", flush=True)
        deadline = time.monotonic() + timeout
        swipes = 0
        while time.monotonic() < deadline:
            if os.getenv("EMU_PID"):
                os.kill(int(os.environ["EMU_PID"]), 0)
            time.sleep(.65)
            try:
                screen = self.dump()
            except (ET.ParseError, subprocess.SubprocessError) as e:
                print(f"Retrying UI dump ({e})", flush=True)
                continue
            if not screen:
                continue
            found = test(screen)
            if found:
                return found
            if scroll and screen.offline() and swipes < 6 and screen.find("导师导览"):
                screen.swipe(reverse=scroll < 0)
                swipes += 1
        raise RuntimeError(f"Timed out waiting for {stage}")

    def start(self):
        self.starts += 1
        if shell("settings", "get", "global", "http_proxy") != "127.0.0.1:1":
            raise RuntimeError("Expected the blocked emulator proxy 127.0.0.1:1 before startup")
        shell("am", "force-stop", APP)
        print(shell("am", "start", "-W", "-n", APP + "/.MainActivity", timeout=60), flush=True)
        self.wait("automatic fallback and dynamic directory",
                  lambda s: s.offline() and s.find("导师速查") and s.find("列表视图"), timeout=150)
        self.proof(f"offline-{self.starts}")

    def core(self):
        # Both the mentor name in the card header and the labelled action open the same detail.
        target = self.wait("first mentor", lambda s: s.find(FIRST, exact=True, body=True)
                           or s.find("评价与资料", FIRST, body=True), scroll=1, timeout=80)
        self.proof("mentor-visible")
        tap(target)
        self.wait("mentor details", lambda s: s.find("关闭详情") and s.find("导师资料")
                  and s.find(FIRST) and s.find("学生评价"))
        self.proof("dialog-open")
        back()
        self.wait("directory after Back", lambda s: s.offline() and not s.find("关闭详情")
                  and s.find("导师导览") and s.find(FIRST))
        self.proof("dialog-closed")
        for count in range(1, 4):
            back()
            time.sleep(1.8)
            activity = shell("dumpsys", "activity", "activities")
            resumed = [line for line in activity.splitlines()
                       if "mResumedActivity" in line or "topResumedActivity=" in line]
            (OUT / "core-activity-after-back.txt").write_text("\n".join(resumed) + "\n")
            if resumed and all(APP + "/" not in line for line in resumed):
                self.wait("launcher after Back", lambda s: not s.app and any(
                    "launcher" in n.get("package", "").lower() or
                    "nexuslauncher" in n.get("package", "") for n, _ in s.nodes))
                self.proof("exit")
                return (f"1.0.7 automatic fallback, {FIRST} details, Android Back closed the "
                        f"dialog and returned to the launcher in {count} additional press(es).")
        raise RuntimeError("Still in the guide after three additional Back presses")

    def pair(self, screen):
        # Detect a compact list by two different visible comparison actions in adjacent rows.
        matches = {}
        for n, box in screen.app:
            match = re.fullmatch(r"将(.+?)加入对比", text(n))
            if match and screen.find(text(n), body=True, exact=True):
                matches[match[1]] = box
        if len(matches) < 2:
            return
        pair = sorted(matches, key=lambda name: matches[name][1])[:2]
        if matches[pair[1]][1] - matches[pair[0]][1] < .30 * (screen.web[3] - screen.web[1]):
            return pair

    def extra(self):
        tap(self.last.find("列表视图"))
        first, second = self.wait("compact list", self.pair, scroll=1, timeout=75)
        self.proof("list")
        tap(self.last.find("将" + first + "加入对比", body=True))
        tap(self.wait("second comparison action", lambda s: s.find("将" + second + "加入对比",
                      body=True), scroll=1))
        tap(self.wait("two selected mentors", lambda s: s.find("从对比中移除", first)
                      and s.find("从对比中移除", second) and s.find("开始对比", body=True), scroll=-1))
        self.wait("comparison table", lambda s: s.find("关闭详情") and s.find("已选2位导师")
                  and s.find(first) and s.find(second) and s.find("研究内容"))
        self.proof("comparison")
        back()
        self.wait("directory after comparison", lambda s: not s.find("关闭详情")
                  and s.find("开始对比") and s.find("从对比中移除", first)
                  and s.find("从对比中移除", second))
        self.proof("comparison-closed")
        tap(self.wait("outcomes tab", lambda s: s.find("学生去向", exact=True)))
        self.wait("outcome filters", lambda s: s.find("学生毕业去向") and s.find("导师关系"))
        self.proof("outcomes")
        tap(self.wait("search", lambda s: s.find("全站搜索")))
        self.wait("search prompt", lambda s: s.find("关闭详情") and s.find("常用入口"))
        shell("input", "text", "dbr")
        self.wait("DBR resolves to first mentor", lambda s: s.find("关闭详情") and s.find(FIRST)
                  and any("dbr" in text(n).lower() and n.get("class") == "android.widget.EditText"
                          for n, _ in s.app))
        self.proof("search")
        return (f"Compact list, {first} and {second} comparison, Android Back retained both, "
                f"student outcomes and global DBR search for {FIRST}.")


    def contacts(self):
        """Run after Session.start() on the disposable, proxy-blocked emulator."""
        tap(self.last.find("更多选项"))
        tap(self.wait("About menu item", lambda s: s.find("关于1.0.7测试版")))
        close = self.wait("native About dialog", lambda s: s.find("雨诺的南审手记1.0.7")
                          and s.find("联系清单保存在本机") and s.find("知道了"))
        self.proof("about")
        tap(close)

        add = f"将{FIRST}加入联系清单"
        remove = f"从联系清单移除{FIRST}"

        def card(s, saved):
            if not s.offline() or s.find("关闭详情") or s.find("知道了"):
                return None
            if saved and not s.find("优先联系"):
                return None
            return s.find(remove if saved else add, body=True)

        def restart():
            # Let onPause finish copying the checklist before a cold process restart.
            shell("input", "keyevent", "KEYCODE_HOME")
            self.wait("activity paused", lambda s: not s.app and any(
                "launcher" in n.get("package", "").lower() for n, _ in s.nodes))
            self.start()

        tap(self.wait("unsaved first mentor", lambda s: card(s, False), scroll=1))
        self.wait("contact added", lambda s: card(s, True))
        self.proof("saved")
        restart()
        self.wait("saved after restart", lambda s: card(s, True), scroll=1)
        self.proof("saved-restarted")

        # A blocked request may fall back before the next UI dump. The open detail
        # must disappear on reload, so a missed Online tap cannot pass this check.
        tap(self.wait("saved mentor", lambda s: s.find(FIRST, exact=True, body=True)
                      or s.find("评价与资料", FIRST, body=True), scroll=1))
        online = self.wait("detail before retry", lambda s: s.find("关闭详情")
                           and s.find("导师资料") and s.find(remove) and s.find("打开最新在线指南"))
        self.proof("before-online-retry")
        if shell("settings", "get", "global", "http_proxy") != "127.0.0.1:1":
            raise RuntimeError("Offline proxy changed before retry")
        tap(online)
        self.wait("automatic return to bundled directory", lambda s: s.offline()
                  and not s.find("关闭详情") and s.find("导师速查") and s.find("列表视图"), timeout=120)
        target = self.wait("contact retained after fallback", lambda s: card(s, True), scroll=1)
        self.proof("retry-fallback")
        tap(target)
        self.wait("contact removed", lambda s: card(s, False) and not s.find(remove))
        self.proof("removed")
        restart()
        self.wait("removal retained", lambda s: card(s, False) and not s.find(remove), scroll=1)
        self.proof("removed-restarted")
        return (f"About 1.0.7 opened and closed. {FIRST} stayed saved across restart and "
                "blocked Online retry. Removal persisted after a second restart.")


    def documents(self):
        """Exercise the offline reader and Android's Create Document flow."""
        data = json.loads(Path("dist/data/site-data.json").read_bytes())
        item = data["downloads"][0]
        filename = "mentor-guide.docx"
        if item["filename"] != filename or not re.fullmatch("[a-f0-9]{64}", item["sha256"]):
            raise RuntimeError("Unexpected first document or missing SHA-256")

        for tab, title, marker, stage in (
            ("学习生活", "南审生活指南", "实习资源", "life"),
            ("原帖索引", "原帖与访谈", "内容主题", "posts"),
            ("资料下载", item["title"], "下载Word文件", "downloads"),
        ):
            tap(self.last.find(tab, exact=True) or self.wait(tab, lambda s: s.find(tab, exact=True)))
            self.wait(title, lambda s: s.offline() and s.find(title) and s.find(marker))
            self.proof(stage)
            if stage == "posts":
                # Android exposes the collapsed select by its label. Its options
                # are accessible in a separate picker after a real tap.
                selector = self.wait("populated posts and topic selector", lambda s:
                    s.find("采用类别") and s.find("找到", "条来源") and next((
                        box for n, box in s.app if n.get("resource-id") == "post-topic"
                        and n.get("clickable") == "true"), None))
                tap(selector)
                option = self.wait("all topics option", lambda s: next((
                    box for n, box in s.nodes if text(n) == "全部主题"), None))
                self.proof("all-topics")
                tap(option)
                self.wait("all posts restored", lambda s: s.offline()
                          and s.find(title) and s.find("找到", "条来源") and not s.find("全部主题"))

        target = "/sdcard/Download/" + filename
        if filename in shell("ls", "-1", "/sdcard/Download").splitlines():
            raise RuntimeError("The target already exists on this emulator")
        tap(self.wait("first Word link", lambda s: s.find("下载Word文件", body=True), scroll=1))

        def save_button(s):
            picker = [(n, box) for n, box in s.nodes if n.get("package", "").endswith(".documentsui")]
            if not any(n.get("class") == "android.widget.EditText" and
                       n.get("text") in (filename, Path(filename).stem) for n, _ in picker):
                return None
            return next((box for n, box in picker if n.get("enabled") == "true"
                         and n.get("clickable") == "true" and
                         (n.get("resource-id", "").endswith("/save") or
                          n.get("text", "").lower() in ("save", "保存"))), None)

        button = self.wait("system Save dialog for " + filename, save_button, timeout=65)
        self.proof("system-save")
        tap(button)
        self.wait("return to downloads", lambda s: s.offline() and s.find(item["title"]))
        self.proof("returned")
        # Writing happens asynchronously after the system picker closes.
        for _ in range(20):
            digest = shell(f"if [ -f {target} ]; then sha256sum {target}; fi")
            if digest and digest.split()[0] == item["sha256"]:
                (OUT / "documents-sha256.txt").write_text(digest + "\n")
                return f"Life, posts and downloads opened offline. Saved and SHA-256 verified {target}."
            time.sleep(.5)
        raise RuntimeError(f"Expected {item['sha256']} for {target}, got {digest or 'no file'}")


def run(mode):
    OUT.mkdir(parents=True, exist_ok=True)
    result = OUT / f"{mode}-result.txt"
    result.write_text("PENDING\n")
    session = None
    try:
        session = Session(mode)
        session.start()
        summary = {"core": session.core, "extra": session.extra, "contacts": session.contacts,
                   "documents": session.documents}[mode]()
    except Exception as error:
        result.write_text(f"FAIL: {error}\n")
        if session:
            try:
                session.proof("failure")
            except (subprocess.SubprocessError, RuntimeError):
                print("Could not record failure screen")
        raise
    finally:
        if session:
            subprocess.run([ADB, "shell", "rm", "-f", session.remote], timeout=10, check=False)
    result.write_text(f"PASS: {summary}\n")
    print(result.read_text(), end="")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["core", "extra", "contacts", "documents"], nargs="?", default="core")
    run(parser.parse_args().mode)
