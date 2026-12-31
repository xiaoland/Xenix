"""Capture Qt window frames for the website and for human PR review."""

import hashlib
import json
import os
import platform
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image
from PySide6.QtCore import Qt, qVersion
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from xenix.config import get_app_paths
from xenix.i18n import TranslationManager
from xenix.ui.conversation.work_process import WorkProcess
from xenix.ui.workbench_inspector import TASKS_TAB

from .answer_recordings import SAMPLES, changes
from .driver import configure_scenario_application, settle_scenario
from .registry import get_scenario
from .replay import INPUTS, Replay
from .stream_case import RECORDING, current
from .stream_recording import play_follow_up


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def capture(widget: QWidget) -> Image.Image:
    frame = widget.grab().toImage().convertToFormat(QImage.Format.Format_RGBA8888)
    return Image.frombytes("RGBA", (frame.width(), frame.height()), bytes(frame.constBits())).convert("RGB")


class Album:
    def __init__(self, output: Path):
        self.output = output
        self.files: list[dict[str, object]] = []
        output.mkdir(exist_ok=True, parents=True)

    def save(self, name: str, source: str, *frames: tuple[Image.Image, int], poster_index: int = 0) -> None:
        poster = frames[poster_index][0]
        if any(image.size != poster.size for image, _ in frames):
            raise ValueError(f"Capture size changed in {name}: {[frame.size for frame, _ in frames]}")
        poster.save(self.output / f"{name}.png")
        self.describe(name, source, poster)
        if len(frames) > 1:
            motion = f"{name}-motion"
            path = self.output / f"{motion}.png"
            frames[0][0].save(
                path,
                save_all=True,
                append_images=[image for image, _ in frames[1:]],
                duration=[duration for _, duration in frames],
                loop=0,
            )
            with Image.open(path) as image:
                if getattr(image, "n_frames", 1) < 2:
                    raise ValueError(f"No visible change in {motion}")
            self.describe(motion, source, poster)

    def describe(self, name: str, source: str, poster: Image.Image) -> None:
        file = self.output / f"{name}.png"
        if source == "value-stream":
            sample = RECORDING
            fixture = json.loads(sample.read_text(encoding="utf-8"))
            title, thread = fixture["case"]["title"], fixture["case"]["thread"]
            origin = dict(
                kind="agent-stream-replay",
                model=fixture["model"],
                generationRevision=fixture["revision"],
                run=fixture["run"],
                generationKey=fixture["generationKey"],
                current=current(),
                attachmentSha256=fixture["attachmentSha256"],
                message=fixture["case"]["message"],
                excerpt="demoFollowUp",
            )
        elif source in SAMPLES:
            origin = dict(kind="widget-fixture")
            title, sample, _ = SAMPLES[source]
            thread = None
        else:
            origin = dict(kind="development-excerpt")
            sample = INPUTS / f"{source}.json"
            data = json.loads(sample.read_text(encoding="utf-8"))
            title, thread = data["title"], data["thread"]
        self.files.append(
            dict(
                file=file.name,
                sha256=digest(file),
                viewport=poster.size,
                case=title,
                origin=origin,
                thread=thread,
                input=sample.resolve().relative_to(Path.cwd()).as_posix(),
                inputSha256=digest(sample),
            )
        )

    def finish(self) -> None:
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        manifest = dict(
            revision=revision,
            platform=platform.system(),
            machine=platform.machine(),
            qt=qVersion(),
            renderer=QApplication.platformName(),
            files=self.files,
        )
        (self.output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


def record(replay: Replay, album: Album) -> None:
    window = replay.window()
    window.resize(1300, 844)
    window.show()
    timeline = window._thread_detail_view.timeline
    bar = timeline._scroll.verticalScrollBar()

    def open_thread(tid: int) -> None:
        window._history_panel.open_thread(tid)
        last = replay.snapshots[tid].events[-1].id
        settle_scenario(
            window, lambda: last in timeline._event_widgets_by_id and timeline._event_widgets_by_id[last].isVisible()
        )
        bar.setValue(0)
        QTest.qWait(120)

    open_thread(633)
    answer = timeline._event_widgets_by_id["633-6"]
    if answer.height() < timeline.height():
        raise RuntimeError("Expected the inline charts in the customer distribution conversation")
    # Frame the work process, first chart and its finding in one view.
    bar.setValue(answer.y() - timeline.height() // 3)
    start = bar.value()
    frames = [(capture(window), 1250)]
    for step in range(1, 19):
        bar.setValue(round(start + (bar.maximum() - start) * step / 18))
        QTest.qWait(35)
        frames.append((capture(window), 1150 if step % 6 == 0 else 70))
    album.save("distribution", "segments", *frames)

    bar.setValue(start + (bar.maximum() - start) // 3)
    QTest.qWait(120)
    frames = []
    QTest.mouseClick(window._inspect_button, Qt.MouseButton.LeftButton)

    def ready() -> bool:
        return window._inspector.isVisible() and not window._inspector.loading

    def save_panel(name: str, source: str) -> None:
        window.resize(1300, 610)
        settle_scenario(window, ready)
        album.save(name, source, (capture(window._inspector), 0))
        window.resize(1300, 844)
        settle_scenario(window, ready)

    settle_scenario(window, ready, timeout_ms=5000)
    frames.append((capture(window), 1300))
    for key in (3303, 3304, 3305):
        window._inspect_artifact(f"artifact://{key}")
        settle_scenario(window, ready, timeout_ms=5000)
        if not any(
            label.isVisible() and label.text() == replay.images[key].title
            for label in window._inspector.findChildren(QLabel)
        ):
            raise RuntimeError(f"Expected the result for {key}")
        frames.append((capture(window), 1550))
        if key == 3303:
            save_panel("cities", "segments")
    album.save("results", "segments", *frames)
    window._close_inspector()

    bar.setValue(0)
    QTest.qWait(260)
    group = timeline.findChild(WorkProcess)
    if group is None:
        raise RuntimeError("Missing work process")
    frames = [(capture(window), 850)]
    QTest.mouseClick(group._toggle, Qt.MouseButton.LeftButton)
    settle_scenario(window, group.steps[0].isVisible)
    frames.append((capture(window), 1250))
    tool = group.steps[0]
    QTest.mouseClick(tool._summary_label, Qt.MouseButton.LeftButton)
    settle_scenario(window, tool._detail_browser.isVisible)
    if not tool._detail_browser.isVisible() or "SELECT" not in tool._detail_browser.toPlainText():
        raise RuntimeError("Expected the recorded query details")
    bar.setValue(group.y() - 12)
    QTest.qWait(100)
    frames.append((capture(window), 2000))
    album.save("query", "segments", frames[-1])
    album.save("steps", "segments", *frames)

    inspector = window._inspector
    open_thread(656)
    frames = [(capture(window), 1300)]
    QTest.mouseClick(window._inspect_button, Qt.MouseButton.LeftButton)
    inspector.show_data()
    settle_scenario(window, ready)
    frames.append((capture(window), 900))
    inspector.open_dataset(305)
    settle_scenario(window, ready)
    bar.setValue(bar.maximum())
    QTest.qWait(120)
    frames.append((capture(window), 2300))
    album.save("dining", "dining", *frames, poster_index=-1)
    save_panel("cleaned", "dining")
    window._close_inspector()

    open_thread(624)
    frames = [(capture(window), 1200)]
    for step in range(1, 13):
        bar.setValue(round(bar.maximum() * step / 12))
        QTest.qWait(35)
        frames.append((capture(window), 1800 if step == 12 else 80))
    album.save("reviews", "reviews", *frames, poster_index=-1)

    open_thread(655)
    frames = [(capture(window), 1650)]
    QTest.mouseClick(window._inspect_button, Qt.MouseButton.LeftButton)
    inspector._tabs.setCurrentIndex(TASKS_TAB)
    jobs = inspector._jobs_view._table
    settle_scenario(window, lambda: ready() and jobs.isVisible() and jobs.rowCount() > 0)
    jobs.scrollToBottom()
    QTest.qWait(130)
    frames.append((capture(window), 2100))
    save_panel("training", "churn")
    window._close_inspector()
    QTest.qWait(200)
    frames.append((capture(window), 1500))
    album.save("churn", "churn", *frames)
    window.close()


def main(output: Path) -> None:
    app = QApplication([])
    configure_scenario_application(app, get_scenario("chat.mixed-timeline"))
    album = Album(output)
    with TemporaryDirectory() as temp:
        home = Path(temp)
        TranslationManager(app, get_app_paths(home=home)).set_locale("zh_CN", persist=False)
        os.environ["XENIX_APP_HOME"] = str(home)
        replay = Replay(home)
        record(replay, album)
        frames = [(capture(widget), duration) for widget, duration in play_follow_up(replay)]
        album.save("value", "value-stream", *frames, poster_index=-1)
        for name in SAMPLES:
            for suffix, width, height in [
                ("", 636, 700 if name == "budget" else 610),
                ("-narrow", 396, 850 if name == "budget" else 680),
            ]:
                frames = [(capture(panel), 1500) for panel in changes(name, width, height)]
                album.save(f"answer-{name}{suffix}", name, *frames)
        album.finish()


if __name__ == "__main__":
    main(Path(sys.argv[1]))
