# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Wake Word Detection Service for AutoBot
Optimized for low CPU usage with configurable wake words and false positive reduction

Issue #54 - Advanced Wake Word Detection Optimization
"""

import asyncio
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Dict, List

try:
    import psutil as _psutil
except ImportError:
    _psutil = None  # psutil optional – CPU monitoring disabled without it

from autobot_shared.logging_manager import get_logger
from services.wake_word_matching import add_word, contains_wake_word, effective_confidence, normalize_text, remove_word
from type_defs.common import Metadata

logger = get_logger(__name__)


class WakeWordState(Enum):
    """Wake word detection states"""

    IDLE = "idle"
    LISTENING = "listening"
    DETECTED = "detected"
    COOLDOWN = "cooldown"
    ERROR = "error"


@dataclass
class WakeWordConfig:
    """Configuration for wake word detection"""

    enabled: bool = True
    wake_words: List[str] = field(default_factory=lambda: ["hey autobot", "ok autobot", "autobot"])
    confidence_threshold: float = 0.7
    cooldown_seconds: float = 2.0
    max_false_positive_rate: float = 0.1
    adaptive_threshold: bool = True
    noise_tolerance: float = 0.3
    sample_rate_hz: int = 16000
    chunk_duration_ms: int = 100
    max_cpu_percent: float = 15.0


@dataclass
class WakeWordEvent:
    """Event when wake word is detected"""

    wake_word: str
    confidence: float
    timestamp: float
    audio_context: bytes | None = None
    metadata: Metadata = field(default_factory=dict)


@dataclass
class DetectionStats:
    """Statistics for wake word detection"""

    total_detections: int = 0
    false_positives: int = 0
    true_positives: int = 0
    total_listening_time: float = 0.0
    average_confidence: float = 0.0
    cpu_usage_percent: float = 0.0
    last_detection_time: float | None = None


@dataclass
class ListeningStatus:
    """Status of the background always-on listening loop (issue #927)"""

    active: bool = False
    duty_cycle_ms: float = 100.0  # Current effective cycle duration in ms
    sleep_ms: float = 0.0  # Current throttle sleep between chunks
    chunks_processed: int = 0
    throttle_events: int = 0  # Count of times CPU limit triggered a sleep


def _get_psutil_process() -> object | None:
    """Return psutil.Process for the current process, or None if unavailable."""
    if _psutil is None:
        return None
    try:
        return _psutil.Process()
    except Exception:
        return None


class WakeWordDetector:
    """
    Efficient wake word detection engine optimized for low CPU usage.

    Features:
    - Multiple configurable wake words
    - Adaptive confidence thresholds
    - False positive reduction
    - CPU usage optimization
    - Background listening with duty cycling
    """

    def __init__(self, config: WakeWordConfig | None = None) -> None:
        """Initialize wake word detector with configuration and adaptive thresholds."""
        self.config = config or WakeWordConfig()
        self.state = WakeWordState.IDLE
        self.stats = DetectionStats()

        # Internal state
        self._listening_task: asyncio.Task | None = None
        self._callbacks: List[Callable[[WakeWordEvent], None]] = []
        self._recent_detections: List[WakeWordEvent] = []
        self._adaptive_thresholds: Dict[str, float] = {}
        self._false_positive_buffer: List[float] = []
        self._start_time: float | None = None
        self._cooldown_end_time: float | None = None  # For sync context cooldown

        # CPU optimization state (issue #927)
        self._listening_status = ListeningStatus()
        self._psutil_process = _get_psutil_process()
        # Prime the CPU percent sampler (first call always returns 0.0)
        if self._psutil_process is not None:
            self._psutil_process.cpu_percent(interval=None)

        # Initialize adaptive thresholds
        for wake_word in self.config.wake_words:
            self._adaptive_thresholds[wake_word.lower()] = self.config.confidence_threshold

        logger.info(
            "WakeWordDetector initialized with %d wake words",
            len(self.config.wake_words),
        )
        logger.info("Wake words: %s", self.config.wake_words)

    def add_wake_word(self, wake_word: str) -> bool:
        """Add a new wake word to detection list; raises ``WakeWordRefused`` for one that fails the checks."""
        if not add_word(self.config.wake_words, wake_word):
            return False
        self._adaptive_thresholds[self.config.wake_words[-1]] = self.config.confidence_threshold
        logger.info("Added wake word: %s", wake_word)
        return True

    def remove_wake_word(self, wake_word: str) -> bool:
        """Remove a wake word from detection list"""
        if not remove_word(self.config.wake_words, wake_word):
            return False
        kept = {word.lower() for word in self.config.wake_words}
        self._adaptive_thresholds = {w: t for w, t in self._adaptive_thresholds.items() if w in kept}
        logger.info("Removed wake word: %s", wake_word)
        return True

    def apply_settings(self, saved: WakeWordConfig) -> None:
        """Take the saved settings (#20976). Learned thresholds stay unless the base threshold changed."""
        keep = saved.confidence_threshold == self.config.confidence_threshold
        was_enabled = self.config.enabled
        learned = self._adaptive_thresholds if keep else {}
        self.config = saved
        self._adaptive_thresholds = {
            word.lower(): learned.get(word.lower(), saved.confidence_threshold) for word in saved.wake_words
        }
        if saved.enabled != was_enabled:
            self.enable() if saved.enabled else self.disable()

    def get_wake_words(self) -> List[str]:
        """Get list of current wake words"""
        return self.config.wake_words.copy()

    def check_text_for_wake_word(self, text: str, confidence: float = 1.0) -> WakeWordEvent | None:
        """Detect a wake word and record it: honours cooldown, updates state on a match.

        The stateful path. For evaluation with no side effects, use :meth:`match_text`.
        """
        if not self.config.enabled:
            return None
        # Check cooldown - support both async and sync contexts
        if self.state == WakeWordState.COOLDOWN:
            if self._cooldown_end_time and time.time() >= self._cooldown_end_time:
                self.state = WakeWordState.LISTENING
                self._cooldown_end_time = None
            else:
                logger.debug("In cooldown period, ignoring detection")
                return None
        event = self.match_text(text, confidence)
        if event:
            self._on_detection(event)
        return event

    def match_text(self, text: str, confidence: float = 1.0) -> WakeWordEvent | None:
        """Evaluate *text* against the wake words without changing any detector state.

        Reads config and adaptive thresholds only -- never cooldown, stats, history
        or callbacks -- so POST /check cannot hold the shared detector in cooldown or
        plant detections that /feedback then trains on (#16247).
        """
        if not self.config.enabled:
            return None
        spoken = normalize_text(text)
        for wake_word in self.config.wake_words:
            wanted = normalize_text(wake_word)
            if not contains_wake_word(spoken, wanted):
                continue
            threshold = self._adaptive_thresholds.get(wake_word.lower(), self.config.confidence_threshold)
            score = effective_confidence(spoken, wanted, confidence)
            if score >= threshold:
                return WakeWordEvent(
                    wake_word=wake_word,
                    confidence=score,
                    timestamp=time.time(),
                    metadata={"original_text": text, "threshold_used": threshold, "detection_method": "text_matching"},
                )
            logger.debug(f"Wake word '{wake_word}' found but confidence {score:.2f} < threshold {threshold:.2f}")
        return None

    def _on_detection(self, event: WakeWordEvent) -> None:
        """Handle wake word detection event"""
        self.stats.total_detections += 1
        self.stats.last_detection_time = event.timestamp

        # Update running average confidence
        n = self.stats.total_detections
        self.stats.average_confidence = (self.stats.average_confidence * (n - 1) + event.confidence) / n

        # Store recent detection
        self._recent_detections.append(event)
        if len(self._recent_detections) > 100:
            self._recent_detections = self._recent_detections[-100:]

        # Enter cooldown to prevent rapid re-triggering
        self._enter_cooldown()

        # Notify callbacks
        for callback in self._callbacks:
            try:
                callback(event)
            except Exception as e:
                logger.error("Error in wake word callback: %s", e)

        logger.info(f"Wake word detected: '{event.wake_word}' " f"(confidence: {event.confidence:.2f})")

    def _enter_cooldown(self) -> None:
        """Enter cooldown state to prevent rapid re-triggering"""
        self.state = WakeWordState.COOLDOWN
        # Set cooldown end time for sync context checking
        self._cooldown_end_time = time.time() + self.config.cooldown_seconds

        def exit_cooldown() -> None:
            """Exit cooldown and resume listening state."""
            if self.state == WakeWordState.COOLDOWN:
                self.state = WakeWordState.LISTENING
                self._cooldown_end_time = None

        # Use threading Timer for non-blocking cooldown (works without event loop)
        timer = threading.Timer(self.config.cooldown_seconds, exit_cooldown)
        timer.daemon = True
        timer.start()

    def report_false_positive(self) -> None:
        """Report that last detection was a false positive"""
        if self._recent_detections:
            last_event = self._recent_detections[-1]
            self.stats.false_positives += 1
            self._false_positive_buffer.append(last_event.confidence)

            # Adapt threshold if too many false positives
            if self.config.adaptive_threshold:
                self._adapt_threshold(last_event.wake_word, increase=True)

            logger.info(
                f"False positive reported for '{last_event.wake_word}'. " f"Total FPs: {self.stats.false_positives}"
            )

    def report_true_positive(self) -> None:
        """Report that last detection was correct"""
        if self._recent_detections:
            last_event = self._recent_detections[-1]
            self.stats.true_positives += 1

            # Potentially lower threshold if many true positives
            if self.config.adaptive_threshold:
                self._adapt_threshold(last_event.wake_word, increase=False)

    def _adapt_threshold(self, wake_word: str, increase: bool) -> None:
        """Adaptively adjust threshold based on false positive rate"""
        wake_word_lower = wake_word.lower()
        current_threshold = self._adaptive_thresholds.get(wake_word_lower, self.config.confidence_threshold)

        if increase:
            # Increase threshold to reduce false positives
            new_threshold = min(current_threshold * 1.1, 0.95)
        else:
            # Decrease threshold slightly for convenience
            fp_rate = self.stats.false_positives / max(self.stats.total_detections, 1)
            if fp_rate < self.config.max_false_positive_rate:
                new_threshold = max(current_threshold * 0.95, 0.5)
            else:
                new_threshold = current_threshold

        self._adaptive_thresholds[wake_word_lower] = new_threshold
        logger.debug(f"Adapted threshold for '{wake_word}': " f"{current_threshold:.2f} -> {new_threshold:.2f}")

    def add_callback(self, callback: Callable[[WakeWordEvent], None]) -> None:
        """Add callback to be called when wake word is detected"""
        self._callbacks.append(callback)

    def remove_callback(self, callback: Callable[[WakeWordEvent], None]) -> None:
        """Remove a callback"""
        if callback in self._callbacks:
            self._callbacks.remove(callback)

    def get_stats(self) -> Metadata:
        """Get detection statistics"""
        total = self.stats.total_detections
        return {
            "total_detections": total,
            "true_positives": self.stats.true_positives,
            "false_positives": self.stats.false_positives,
            "accuracy": self.stats.true_positives / max(total, 1) * 100,
            "average_confidence": self.stats.average_confidence,
            "total_listening_time": self.stats.total_listening_time,
            "cpu_usage_percent": self.stats.cpu_usage_percent,
            "last_detection_time": self.stats.last_detection_time,
            "current_state": self.state.value,
            "adaptive_thresholds": self._adaptive_thresholds.copy(),
        }

    def reset_stats(self) -> None:
        """Reset all statistics"""
        self.stats = DetectionStats()
        self._false_positive_buffer.clear()
        logger.info("Wake word detection statistics reset")

    def get_config(self) -> Metadata:
        """Get current configuration"""
        return {
            "enabled": self.config.enabled,
            "wake_words": self.config.wake_words,
            "confidence_threshold": self.config.confidence_threshold,
            "cooldown_seconds": self.config.cooldown_seconds,
            "max_false_positive_rate": self.config.max_false_positive_rate,
            "adaptive_threshold": self.config.adaptive_threshold,
            "noise_tolerance": self.config.noise_tolerance,
            "max_cpu_percent": self.config.max_cpu_percent,
        }

    def update_config(self, updates: Metadata) -> None:
        """Update configuration"""
        for key, value in updates.items():
            if hasattr(self.config, key):
                setattr(self.config, key, value)
                logger.info("Updated config %s = %s", key, value)

        # Re-initialize adaptive thresholds if wake words changed
        if "wake_words" in updates:
            for wake_word in self.config.wake_words:
                if wake_word.lower() not in self._adaptive_thresholds:
                    self._adaptive_thresholds[wake_word.lower()] = self.config.confidence_threshold

    def enable(self) -> None:
        """Enable wake word detection"""
        self.config.enabled = True
        self.state = WakeWordState.LISTENING
        logger.info("Wake word detection enabled")

    def disable(self) -> None:
        """Disable wake word detection"""
        self.config.enabled = False
        self.state = WakeWordState.IDLE
        logger.info("Wake word detection disabled")

    # ------------------------------------------------------------------
    # CPU optimization: background listening loop (issue #927)
    # ------------------------------------------------------------------

    def _sample_cpu_percent(self) -> float:
        """Sample current process CPU usage; returns 0.0 if psutil unavailable."""
        if self._psutil_process is None:
            return 0.0
        try:
            cpu = self._psutil_process.cpu_percent(interval=None)
            self.stats.cpu_usage_percent = cpu
            return cpu
        except Exception:
            return 0.0

    def _calculate_duty_sleep_ms(self) -> float:
        """
        Return sleep duration (ms) needed to stay under max_cpu_percent.

        Linear scale: 0 ms at 50 % of limit → 500 ms at 200 % of limit.
        This provides gradual back-off rather than hard throttling.
        """
        cpu = self.stats.cpu_usage_percent  # updated by _sample_cpu_percent in loop
        max_cpu = self.config.max_cpu_percent
        low_watermark = max_cpu * 0.5
        high_watermark = max_cpu * 2.0

        if cpu <= low_watermark:
            return 0.0
        if cpu >= high_watermark:
            return 500.0
        ratio = (cpu - low_watermark) / (high_watermark - low_watermark)
        return ratio * 500.0

    async def start_listening(
        self,
        audio_callback: Callable[[], bytes | None] | None = None,
    ) -> None:
        """
        Start the always-on background listening loop (issue #927).

        Args:
            audio_callback: Optional callable returning raw audio bytes per chunk.
                            Pass None to run in standby/text-only mode.
        """
        if self._listening_status.active:
            logger.warning("Background listening already active")
            return
        self._listening_status.active = True
        self.state = WakeWordState.LISTENING
        self._listening_task = asyncio.create_task(self._listening_loop(audio_callback))
        logger.info("Background listening started (max_cpu=%.1f%%)", self.config.max_cpu_percent)

    async def stop_listening(self) -> None:
        """Stop the always-on background listening loop."""
        self._listening_status.active = False
        if self._listening_task and not self._listening_task.done():
            self._listening_task.cancel()
            try:
                await self._listening_task
            except asyncio.CancelledError:
                pass
        self.state = WakeWordState.IDLE
        logger.info("Background listening stopped")

    async def _listening_loop(
        self,
        audio_callback: Callable[[], bytes | None] | None,
    ) -> None:
        """
        Core duty-cycling listening loop with CPU throttle.

        Listens for one chunk_duration_ms window, then sleeps for a
        CPU-proportional duration before the next window.
        """
        chunk_s = self.config.chunk_duration_ms / 1000.0
        while self._listening_status.active:
            start = time.monotonic()
            try:
                await self._process_audio_chunk(audio_callback)
                self._listening_status.chunks_processed += 1
            except Exception as exc:
                logger.error("Error in listening loop chunk: %s", exc)

            self._sample_cpu_percent()  # refresh stat before throttle decision
            sleep_ms = self._calculate_duty_sleep_ms()
            self._listening_status.sleep_ms = sleep_ms
            self._listening_status.duty_cycle_ms = self.config.chunk_duration_ms + sleep_ms
            if sleep_ms > 0:
                self._listening_status.throttle_events += 1
                await asyncio.sleep(sleep_ms / 1000.0)
            else:
                remaining = chunk_s - (time.monotonic() - start)
                await asyncio.sleep(max(remaining, 0))

    async def _process_audio_chunk(
        self,
        audio_callback: Callable[[], bytes | None] | None,
    ) -> None:
        """Process one audio chunk; tracks listening time even when no callback."""
        self.stats.total_listening_time += self.config.chunk_duration_ms / 1000.0
        if audio_callback is None:
            return
        audio_data = audio_callback()
        if audio_data is None:
            return
        # Audio → VAD → STT → wake-word check pipeline hook point.
        # Downstream integration passes transcribed text via check_text_for_wake_word.

    def get_listening_status(self) -> Metadata:
        """Return background listening status including CPU metrics (issue #927)."""
        return {
            "active": self._listening_status.active,
            "duty_cycle_ms": self._listening_status.duty_cycle_ms,
            "sleep_ms": self._listening_status.sleep_ms,
            "chunks_processed": self._listening_status.chunks_processed,
            "throttle_events": self._listening_status.throttle_events,
            "current_cpu_percent": self.stats.cpu_usage_percent,
            "max_cpu_percent": self.config.max_cpu_percent,
        }


# Singleton instance for global access (thread-safe)
_wake_word_detector: WakeWordDetector | None = None
_wake_word_detector_lock = threading.Lock()


def get_wake_word_detector() -> WakeWordDetector:
    """Get or create the global wake word detector instance (thread-safe)."""
    global _wake_word_detector
    if _wake_word_detector is None:
        with _wake_word_detector_lock:
            # Double-check after acquiring lock
            if _wake_word_detector is None:
                _wake_word_detector = WakeWordDetector()
    return _wake_word_detector


def reset_wake_word_detector() -> None:
    """Reset the global wake word detector instance (thread-safe)."""
    global _wake_word_detector
    with _wake_word_detector_lock:
        _wake_word_detector = None
