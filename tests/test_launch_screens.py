"""What the user sees while Attention starts: the first-run steps, or just the logo when it was set up before."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WINDOW = (ROOT / "native/WorkWindow.swift").read_text()
SCRIPT = (ROOT / "src/attention/resources/web/secretary.js").read_text()


def test_the_mac_app_counts_the_same_steps_as_the_window():
    """User feedback 2026-12-08: the Mac app said 2/6 while the window's checklist has five steps."""
    steps = re.search(r'const WELCOME_STEPS = localized\(\[(.*?)\]\)', SCRIPT).group(1)
    assert int(re.search(r"static let steps = (\d+)", WINDOW).group(1)) == steps.count('"') // 2
    assert "/6" not in WINDOW and "/ 6" not in WINDOW


def test_reopening_after_a_stop_shows_the_logo_not_the_setup_steps():
    branch = WINDOW.split("if self.userQuitBefore() {", 1)[1].split("return", 1)[0]
    assert "showRelaunch()" in branch and "handleDisconnectedAction" not in branch
    assert 'relaunchHTML(line: L("正在叫醒秘书"))' in WINDOW.split("private func showRelaunch()", 1)[1].split("}", 1)[0]
    page = WINDOW.split("static func relaunchHTML(line", 1)[1]
    assert "breathe" in page and "prefers-reduced-motion" in page


def test_restarting_to_update_shows_the_same_logo_screen():
    updating = WINDOW.split("private func showUpdating(", 1)[1].split("\n    }", 1)[0]
    assert 'relaunchHTML(line: String(format: L("正在更新到 %@"), version))' in updating


def test_each_first_run_step_in_the_mac_app_stays_up_a_second():
    assert "static let stepMinimum: TimeInterval = 1.0" in WINDOW
    handler = WINDOW.split("@objc private func handleDisconnectedAction()", 1)[1].split("private func showRelaunch", 1)[0]
    assert "asyncAfter(deadline: .now() + WorkWindow.stepMinimum)" in handler
    assert "startBackground(shownAt: Date(), minimum: WorkWindow.stepMinimum)" in handler


def test_each_step_in_the_window_stays_up_a_second_even_when_done_sooner():
    if not shutil.which("node"):
        pytest.skip("node is required")
    snippet = SCRIPT[SCRIPT.index("  const WELCOME_STEP_MINIMUM"):SCRIPT.index("  async function runWelcome()")]
    program = """
    let clock = 10000; const waits = [], shown = [];
    const pause = ms => { waits.push(Math.max(0, ms)); clock += Math.max(0, ms); return Promise.resolve(); };
    Date.now = () => clock;
    const welcomeStep = n => shown.push(n);
    """ + snippet + """
    (async () => {
      await nextWelcomeStep(1);            // the first step shows at once
      clock += 200; await nextWelcomeStep(2);   // its work took 0.2 s: hold it 0.8 s more
      clock += 1500; await nextWelcomeStep(3);  // slower than a second: no extra wait
      console.log(JSON.stringify({waits, shown}));
    })();
    """
    result = subprocess.run(["node", "-e", program], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == '{"waits":[0,800,0],"shown":[1,2,3]}'


def test_clicking_the_dock_icon_while_starting_does_not_start_again():
    """Request #1: clicking the Dock icon while Attention was still starting ran the whole start again (another
    start request, another start_work) and reloaded the screen: the logo restarted and first-run setup jumped back to
    its first step. While a start is under way, reopening only brings the window forward."""
    opening = WINDOW.split("    func open() {", 1)[1].split("\n    }", 1)[0]
    front, rest = opening.split("if starting { return }", 1)
    assert "makeKeyAndOrderFront" in front and "client.connect" not in front
    assert "client.connect" in rest
    start = WINDOW.split("private func startBackground(shownAt: Date, minimum: TimeInterval) {", 1)[1].split("\n    }\n", 1)[0]
    assert start.lstrip().startswith("guard !starting else { return }")
    assert "starting = true" in start
    # Every way out of a start clears it: success (before the window opens again) and each failure.
    assert start.count("self.starting = false") >= 3
    handler = WINDOW.split("@objc private func handleDisconnectedAction()", 1)[1].split("private func showRelaunch", 1)[0]
    assert "guard !starting else { return }" in handler and "starting = true" in handler
