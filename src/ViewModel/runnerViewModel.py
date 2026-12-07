"""Own one runner session and its temporary input controller."""

from math import ceil
from time import monotonic

from Classes.controllerState import KeyboardController
from Classes.eventClass import EventClass, EventType
from Game.week1_game import InfiniteRunner
from Stream.dataStream import StreamType
from Stream.gameControlStream import (
    ALPHA_WINDOW, GameControlStream, channel_count, latest_label,
    source_chain, stopped_sources,
)


class RunnerViewModel(EventClass):
    CALIBRATION_SECONDS = 10.0

    def __init__(self, user_model, game_factory=InfiniteRunner):
        super().__init__()
        self.user_model = user_model
        self.game_factory = game_factory
        self.mode = "keyboard"
        self.source = None
        self.active_label = "eyesOpen"
        self.channel_index = 0
        self.invert = False
        self.controller = None
        self.game = None
        self._dependencies = []
        self.calibrated_threshold = None
        self.calibration_message = "Calibrate before starting a run."
        self.calibration_remaining = None
        self._calibration_controller = None
        self._calibration_context = None
        self._calibration_warm_started = None
        self._calibration_started = None
        self._calibration_mean = 0.0
        self._calibration_count = 0
        self.subscribe_to_subject(user_model)

    def available_sources(self):
        types = ({StreamType.CONTROL} if self.mode == "label" else
                 {StreamType.FILTER, StreamType.DEVICE, StreamType.SOFTWARE})
        return [source for source in self.user_model.get_streams()
                if source.stream_type in types] if self.mode != "keyboard" else []

    def select_mode(self, mode):
        self._check_selection_unlocked()
        if mode not in ("keyboard", "label", "alpha"):
            raise ValueError("Choose a controller type")
        self.mode = mode
        self.source = None
        self.channel_index = 0
        self.cancel_calibration()

    def select_source(self, source):
        self._check_selection_unlocked()
        if source not in self.available_sources():
            raise ValueError("Choose a current inventory source")
        if self.source is not source:
            self.source = source
            self.channel_index = 0
            self.cancel_calibration()

    def select_channel(self, channel_index):
        self._check_selection_unlocked()
        if self.channel_index != channel_index:
            self.channel_index = channel_index
            self.cancel_calibration()

    def _check_selection_unlocked(self):
        if self.calibrating:
            raise ValueError("Finish or cancel calibration before changing input")

    def input_status(self):
        """Return an input issue independent of calibration readiness."""
        if self.mode == "keyboard":
            return ""
        if self.source not in self.available_sources():
            return "Choose a current inventory source"
        try:
            stopped = stopped_sources(self.source)
            if stopped:
                return "Start in Inventory: " + ", ".join(stopped)
            if self.mode == "alpha":
                capacity = self.source.data.maxlen
                if capacity is not None and capacity < ALPHA_WINDOW:
                    return f"Alpha input needs a buffer of at least {ALPHA_WINDOW} samples"
                if not 0 <= self.channel_index < channel_count(self.source):
                    return "Choose an available channel"
        except (ValueError, TypeError) as error:
            return str(error)
        return ""

    @property
    def calibrating(self):
        return self._calibration_controller is not None

    def _input_context(self):
        # Thread identity also detects a stop/restart between UI polls.
        chain = tuple(source_chain(self.source))
        inventory = self.user_model.get_streams()
        return (self.mode, self.source, self.channel_index,
                tuple((stream, stream._stream_thread) for stream in chain),
                tuple(stream for stream in chain if stream in inventory))

    def check_calibration(self):
        """Invalidate the next run's baseline without interrupting this run."""
        if self._calibration_context is None:
            return
        issue = self.input_status()
        if not issue and self._input_context() != self._calibration_context:
            issue = "Input changed"
        if issue:
            self.cancel_calibration(f"{issue}. Calibrate again before the next run.")

    def setup_status(self):
        self.check_calibration()
        issue = self.input_status()
        if issue:
            return issue
        if self.mode == "alpha":
            if self.calibrating:
                return "Calibration in progress"
            if self.calibrated_threshold is None:
                return "Calibrate before starting a run"
        return ""

    def start_calibration(self):
        if self.game is not None or self.mode != "alpha":
            raise ValueError("Choose the alpha controller in setup to calibrate")
        self._check_selection_unlocked()
        issue = self.input_status()
        if issue:
            raise ValueError(issue)
        self.cancel_calibration()
        self._calibration_context = self._input_context()
        # Sample on the setup polling timer; no extra worker thread is needed.
        self._calibration_controller = GameControlStream(
            self.source, mode="alpha", channel_index=self.channel_index)
        self.calibration_message = "Waiting for signal… Keep your eyes open and relax."

    def cancel_calibration(self, message="Calibrate before starting a run."):
        if self._calibration_controller is not None:
            self._calibration_controller.stop()
        self._calibration_controller = None
        self._calibration_context = None
        self.calibrated_threshold = None
        self.calibration_remaining = None
        self._calibration_warm_started = None
        self._calibration_started = None
        self._calibration_mean = 0.0
        self._calibration_count = 0
        self.calibration_message = message

    def advance_calibration(self):
        """Collect smoothed readings after a full smoothing-window warm-up."""
        self.check_calibration()
        if not self.calibrating:
            return
        state = self._calibration_controller.update_once()
        if not state.ready:
            if state.status == "waiting" and self._calibration_warm_started is None:
                self.calibration_message = (
                    "Waiting for signal… Keep your eyes open and relax.")
            else:
                self.cancel_calibration(f"Calibration cancelled: {state.message}. Try again.")
            return
        now = monotonic()
        if self._calibration_warm_started is None:
            self._calibration_warm_started = now
        if now - self._calibration_warm_started < GameControlStream.POWER_AVERAGE_SECONDS:
            self.calibration_message = (
                "Warming up… Keep your eyes open and relax.")
            return
        if self._calibration_started is None:
            self._calibration_started = now
        self._calibration_count += 1
        self._calibration_mean += (
            state.power - self._calibration_mean) / self._calibration_count
        elapsed = now - self._calibration_started
        self.calibration_remaining = max(0, ceil(self.CALIBRATION_SECONDS - elapsed))
        if elapsed < self.CALIBRATION_SECONDS:
            self.calibration_message = (
                f"Keep your eyes open and relax. {self.calibration_remaining} seconds remaining.")
            return
        self.calibrated_threshold = self._calibration_mean
        self._calibration_controller.stop()
        self._calibration_controller = None
        self.calibration_message = (
            f"Calibration complete. Threshold: {self.calibrated_threshold:.6g}")

    def preview_label(self):
        if self.source is None:
            return "Waiting for a source"
        try:
            label = latest_label(self.source)
            return "Waiting for a label" if label is None else label
        except (ValueError, TypeError) as error:
            return str(error)

    def start_run(self):
        if self.game is not None:
            raise ValueError("Return to setup before starting another run")
        issue = self.setup_status()
        if issue:
            raise ValueError(issue)
        if self.mode == "keyboard":
            self.controller = KeyboardController()
        else:
            self.controller = GameControlStream(
                self.source, mode=self.mode, active_label=self.active_label,
                channel_index=self.channel_index, invert=self.invert,
                threshold=self.calibrated_threshold if self.mode == "alpha" else None)
            # Track identity, including registered upstream dependencies.
            inventory = self.user_model.get_streams()
            self._dependencies = [source for source in source_chain(self.source)
                                  if source in inventory]
        try:
            if isinstance(self.controller, GameControlStream):
                self.controller.start()
            self.game = self.game_factory(
                size=(800, 600), fps=80,
                read_controller=self.controller.read_state)
            self.game.start()
        except Exception:
            self.stop_run()
            raise

    def set_keyboard(self, active):
        if isinstance(self.controller, KeyboardController):
            self.controller.set_active(active)

    def restart(self):
        if self.game is not None:
            self.game.request_restart()

    def stop_run(self):
        if self.game is not None:
            self.game.stop()
            self.game = None
        if isinstance(self.controller, GameControlStream):
            self.controller.stop()
        self.controller = None
        self._dependencies = []

    def on_notify(self, eventData, event):
        if event in (EventType.STREAMUPDATE, EventType.STREAMLISTUPDATE,
                     EventType.STREAMTOGGLED):
            self.check_calibration()
            if isinstance(self.controller, GameControlStream):
                inventory = self.user_model.get_streams()
                if any(source not in inventory for source in self._dependencies):
                    self.controller.invalidate(
                        "Source removed or replaced. Choose Change controller.")
                else:
                    self.controller.update_once()
            self.notify(None, event)

    def dispose(self):
        self.cancel_calibration()
        self.stop_run()
        super().dispose()
