# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""
AutoBot Phase 9 Comprehensive Performance Monitoring System
Advanced GPU/NPU utilization tracking, multi-modal AI performance monitoring,
and real-time system optimization for Intel Ultra 9 185H + RTX 4070 hardware.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import defaultdict, deque
from dataclasses import asdict
from typing import Any, Dict, List

from autobot_shared.async_compat import run_or_schedule
from autobot_shared.logging_manager import get_logger

# Import existing monitoring infrastructure
from utils.performance_monitoring.analyzers import AlertAnalyzer, RecommendationGenerator
from utils.performance_monitoring.collectors import (
    GPUCollector,
    MultiModalCollector,
    NPUCollector,
    ServiceCollector,
    SystemCollector,
)
from utils.performance_monitoring.decorator import monitor_performance  # noqa: F401 - re-export
from utils.performance_monitoring.hardware import HardwareDetector
from utils.performance_monitoring.metrics import (
    GPUMetrics,
    MultiModalMetrics,
    NPUMetrics,
    ServicePerformanceMetrics,
    SystemPerformanceMetrics,
)
from utils.performance_monitoring.reporting import persist_metrics, summarize_metrics
from utils.performance_monitoring.types import DEFAULT_PERFORMANCE_BASELINES

logger = get_logger(__name__)


class HardwarePerformanceMonitor:
    """
    Comprehensive Phase 9 performance monitoring system for AutoBot.
    Focuses on GPU/NPU acceleration, multi-modal AI performance, and
    distributed system optimization.
    """

    def __init__(self):
        self.logger = get_logger(__name__)
        self.monitoring_active = False
        self.collection_interval = 5.0  # Collect metrics every 5 seconds
        self.retention_hours = 24

        # Performance data buffers
        self.gpu_metrics_buffer = deque(maxlen=1440)  # 2 hours at 5s intervals
        self.npu_metrics_buffer = deque(maxlen=1440)
        self.multimodal_metrics_buffer = deque(maxlen=1440)
        self.system_metrics_buffer = deque(maxlen=1440)
        self.service_metrics_buffer = defaultdict(lambda: deque(maxlen=1440))

        # Performance baselines and thresholds
        self.performance_baselines = dict(DEFAULT_PERFORMANCE_BASELINES)

        # Real-time alerting
        self.alert_callbacks = []
        self.performance_alerts = deque(maxlen=100)

        # Hardware acceleration tracking
        self.gpu_available = HardwareDetector.check_gpu_availability()
        self.npu_available = HardwareDetector.check_npu_availability()

        # Redis client for persistent storage
        self.redis_client = None
        self._initialize_redis()

        # Background monitoring task
        self.monitoring_task = None

        self.logger.info("Phase 9 Performance Monitor initialized")
        self.logger.info(f"GPU Available: {self.gpu_available}")
        self.logger.info(f"NPU Available: {self.npu_available}")

    def _initialize_redis(self):
        """Initialize Redis client for metrics storage. Issue #694."""
        try:
            from autobot_shared.redis_client import get_redis_client

            self.redis_client = get_redis_client(async_client=False, database="analytics")
            self.redis_client.ping()
            self.logger.info("Redis client initialized for performance metrics")
        except Exception as e:
            self.logger.warning(f"Could not initialize Redis for performance metrics: {e}")
            self.redis_client = None

    async def collect_gpu_metrics(self) -> GPUMetrics | None:
        """The first GPU's metrics."""
        return await GPUCollector(self.gpu_available).collect()

    async def collect_npu_metrics(self) -> NPUMetrics | None:
        """Intel NPU metrics."""
        return await NPUCollector(self.npu_available).collect()

    async def collect_multimodal_metrics(self) -> MultiModalMetrics | None:
        """Multi-modal processing metrics."""
        return await MultiModalCollector(self.redis_client).collect()

    async def collect_system_performance_metrics(self) -> SystemPerformanceMetrics:
        """Host CPU, memory, disk and process figures."""
        return await SystemCollector().collect()

    async def collect_service_performance_metrics(self) -> List[ServicePerformanceMetrics]:
        """Metrics for all distributed services; this monitor reports an unreachable one as critical."""
        return await ServiceCollector(self.redis_client, unreachable_status="critical").collect()

    def _handle_gather_exceptions(self, results: tuple) -> tuple:
        """Handle exceptions from asyncio.gather results. Issue #620."""
        (
            gpu_metrics,
            npu_metrics,
            multimodal_metrics,
            system_metrics,
            service_metrics,
        ) = results

        if isinstance(gpu_metrics, Exception):
            self.logger.error(f"GPU metrics collection failed: {gpu_metrics}")
            gpu_metrics = None

        if isinstance(npu_metrics, Exception):
            self.logger.error(f"NPU metrics collection failed: {npu_metrics}")
            npu_metrics = None

        if isinstance(multimodal_metrics, Exception):
            self.logger.error(f"Multimodal metrics collection failed: {multimodal_metrics}")
            multimodal_metrics = None

        if isinstance(system_metrics, Exception):
            self.logger.error(f"System metrics collection failed: {system_metrics}")
            system_metrics = None

        if isinstance(service_metrics, Exception):
            self.logger.error(f"Service metrics collection failed: {service_metrics}")
            service_metrics = []

        return (
            gpu_metrics,
            npu_metrics,
            multimodal_metrics,
            system_metrics,
            service_metrics,
        )

    def _store_metrics_in_buffers(
        self,
        gpu_metrics: "GPUMetrics" | None,
        npu_metrics: "NPUMetrics" | None,
        multimodal_metrics: "MultiModalMetrics" | None,
        system_metrics: "SystemPerformanceMetrics" | None,
        service_metrics: List["ServicePerformanceMetrics"] | None,
    ) -> None:
        """Store collected metrics in appropriate buffers. Issue #620."""
        if gpu_metrics:
            self.gpu_metrics_buffer.append(gpu_metrics)
        if npu_metrics:
            self.npu_metrics_buffer.append(npu_metrics)
        if multimodal_metrics:
            self.multimodal_metrics_buffer.append(multimodal_metrics)
        if system_metrics:
            self.system_metrics_buffer.append(system_metrics)

        for service_metric in service_metrics or []:
            self.service_metrics_buffer[service_metric.service_name].append(service_metric)

    def _build_metrics_dict(
        self,
        gpu_metrics: "GPUMetrics" | None,
        npu_metrics: "NPUMetrics" | None,
        multimodal_metrics: "MultiModalMetrics" | None,
        system_metrics: "SystemPerformanceMetrics" | None,
        service_metrics: List["ServicePerformanceMetrics"] | None,
    ) -> Dict[str, Any]:
        """Build raw metrics dictionary for Redis persistence. Issue #620."""
        return {
            "gpu": gpu_metrics,
            "npu": npu_metrics,
            "multimodal": multimodal_metrics,
            "system": system_metrics,
            "services": service_metrics,
        }

    def _build_metrics_response(self, metrics_dict: Dict[str, Any]) -> Dict[str, Any]:
        """Build the metrics response dictionary. Issue #620."""
        return {
            "timestamp": time.time(),
            "gpu": asdict(metrics_dict["gpu"]) if metrics_dict["gpu"] else None,
            "npu": asdict(metrics_dict["npu"]) if metrics_dict["npu"] else None,
            "multimodal": (asdict(metrics_dict["multimodal"]) if metrics_dict["multimodal"] else None),
            "system": (asdict(metrics_dict["system"]) if metrics_dict["system"] else None),
            "services": [asdict(s) for s in (metrics_dict["services"] or [])],
            "collection_successful": True,
        }

    def _build_error_response(self) -> Dict[str, Any]:
        """Build error response for failed metrics collection. Issue #620."""
        return {
            "timestamp": time.time(),
            "collection_successful": False,
            "error": "Internal server error",
        }

    async def _collect_and_process_metrics(self) -> Dict[str, Any]:
        """Collect, store, and persist all metrics. Issue #620."""
        tasks = [
            self.collect_gpu_metrics(),
            self.collect_npu_metrics(),
            self.collect_multimodal_metrics(),
            self.collect_system_performance_metrics(),
            self.collect_service_performance_metrics(),
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        processed = self._handle_gather_exceptions(results)

        self._store_metrics_in_buffers(*processed)

        metrics_dict = self._build_metrics_dict(*processed)
        await persist_metrics(self.redis_client, metrics_dict, self.retention_hours * 3600)

        return self._build_metrics_response(metrics_dict)

    async def collect_all_metrics(self) -> Dict[str, Any]:
        """Collect all performance metrics in parallel. Issue #620."""
        try:
            return await self._collect_and_process_metrics()
        except Exception as e:
            self.logger.error(f"Error collecting all metrics: {e}")
            return self._build_error_response()

    async def start_monitoring(self):
        """Start continuous performance monitoring"""
        if self.monitoring_active:
            self.logger.warning("Performance monitoring already active")
            return

        self.monitoring_active = True
        self.logger.info("Starting Phase 9 comprehensive performance monitoring...")

        self.monitoring_task = asyncio.create_task(self._monitoring_loop())

        return self.monitoring_task

    async def _monitoring_loop(self):
        """Main monitoring loop"""
        while self.monitoring_active:
            try:
                # Collect all metrics
                metrics = await self.collect_all_metrics()

                # Analyze for performance issues and alerts
                await self._analyze_performance_and_generate_alerts(metrics)

                # Log performance summary
                self._log_performance_summary(metrics)

                # Wait for next collection cycle
                await asyncio.sleep(self.collection_interval)

            except Exception as e:
                self.logger.error(f"Error in monitoring loop: {e}")
                await asyncio.sleep(self.collection_interval)

    async def _analyze_performance_and_generate_alerts(self, metrics: Dict[str, Any]):
        """
        Analyze metrics and generate performance alerts.
        """
        try:
            alerts = AlertAnalyzer(self.performance_baselines).analyze_all(metrics)
            await self._store_and_notify_alerts(alerts)
        except Exception as e:
            self.logger.error(f"Error analyzing performance: {e}")

    async def _store_and_notify_alerts(self, alerts: List[Dict[str, Any]]) -> None:
        """Store alerts and trigger callbacks. Issue #620."""
        for alert in alerts:
            self.performance_alerts.append(alert)
        if alerts:
            for callback in self.alert_callbacks:
                try:
                    await callback(alerts)
                except Exception as e:
                    self.logger.error(f"Error in alert callback: {e}")

    def _log_performance_summary(self, metrics: Dict[str, Any]):
        """Log comprehensive performance summary"""
        try:
            self.logger.info("PHASE9 PERFORMANCE: %s", summarize_metrics(metrics))
        except Exception as e:
            self.logger.error("Error logging performance summary: %s", e)

    async def stop_monitoring(self):
        """Stop performance monitoring"""
        if not self.monitoring_active:
            return

        self.monitoring_active = False

        if self.monitoring_task:
            self.monitoring_task.cancel()
            try:
                await self.monitoring_task
            except asyncio.CancelledError:
                pass

        self.logger.info("Phase 9 performance monitoring stopped")

    def get_current_performance_dashboard(self) -> Dict[str, Any]:
        """Get comprehensive performance dashboard data"""
        try:
            dashboard = {
                "timestamp": time.time(),
                "monitoring_active": self.monitoring_active,
                "hardware_acceleration": {
                    "gpu_available": self.gpu_available,
                    "npu_available": self.npu_available,
                },
                "performance_baselines": self.performance_baselines,
                "recent_alerts": list(self.performance_alerts)[-10:],  # Last 10 alerts
            }

            # Add latest metrics
            if self.gpu_metrics_buffer:
                dashboard["gpu"] = asdict(self.gpu_metrics_buffer[-1])

            if self.npu_metrics_buffer:
                dashboard["npu"] = asdict(self.npu_metrics_buffer[-1])

            if self.multimodal_metrics_buffer:
                dashboard["multimodal"] = asdict(self.multimodal_metrics_buffer[-1])

            if self.system_metrics_buffer:
                dashboard["system"] = asdict(self.system_metrics_buffer[-1])

            # Add service statuses
            dashboard["services"] = {}
            for service_name, service_buffer in self.service_metrics_buffer.items():
                if service_buffer:
                    dashboard["services"][service_name] = asdict(service_buffer[-1])

            # Calculate performance trends
            dashboard["trends"] = self._calculate_performance_trends()

            return dashboard

        except Exception as e:
            self.logger.error(f"Error generating performance dashboard: {e}")
            return {"error": "Internal server error", "timestamp": time.time()}

    def _determine_trend_direction(self, values: List[float]) -> str:
        """Determine trend direction from a list of values.

        Compares first and last values to determine if the trend is
        increasing, decreasing, or stable. Issue #620.
        """
        if values[-1] > values[0]:
            return "increasing"
        elif values[-1] < values[0]:
            return "decreasing"
        return "stable"

    def _calculate_gpu_utilization_trend(self) -> Dict[str, Any] | None:
        """Calculate GPU utilization trend from recent metrics.

        Returns trend data if sufficient GPU metrics are available. Issue #620.
        """
        if len(self.gpu_metrics_buffer) < 5:
            return None
        recent_gpu = list(self.gpu_metrics_buffer)[-5:]
        utilizations = [g.utilization_percent for g in recent_gpu]
        return {
            "average": round(sum(utilizations) / len(utilizations), 1),
            "trend": self._determine_trend_direction(utilizations),
        }

    def _calculate_system_trends(self) -> Dict[str, Dict[str, Any]]:
        """Calculate CPU load and memory usage trends from recent metrics.

        Returns trend data for cpu_load and memory_usage if sufficient
        system metrics are available. Issue #620.
        """
        trends = {}
        if len(self.system_metrics_buffer) < 5:
            return trends

        recent_system = list(self.system_metrics_buffer)[-5:]
        loads = [s.cpu_load_1m for s in recent_system]
        trends["cpu_load"] = {
            "average": round(sum(loads) / len(loads), 2),
            "trend": self._determine_trend_direction(loads),
        }

        memory_usage = [s.memory_usage_percent for s in recent_system]
        trends["memory_usage"] = {
            "average": round(sum(memory_usage) / len(memory_usage), 1),
            "trend": self._determine_trend_direction(memory_usage),
        }
        return trends

    def _calculate_performance_trends(self) -> Dict[str, Any]:
        """Calculate performance trends from recent metrics.

        Aggregates GPU utilization and system trends. Issue #620.
        """
        try:
            trends = {}

            gpu_trend = self._calculate_gpu_utilization_trend()
            if gpu_trend:
                trends["gpu_utilization"] = gpu_trend

            trends.update(self._calculate_system_trends())

            return trends

        except Exception as e:
            self.logger.error(f"Error calculating performance trends: {e}")
            return {}

    def add_alert_callback(self, callback):
        """Add callback function for performance alerts"""
        self.alert_callbacks.append(callback)

    def get_performance_optimization_recommendations(self) -> List[Dict[str, Any]]:
        """Generate recommendations from the newest buffered samples."""
        try:
            latest_npu = self.npu_metrics_buffer[-1] if self.npu_available and self.npu_metrics_buffer else None
            return RecommendationGenerator().generate_all(
                self.gpu_metrics_buffer[-1] if self.gpu_metrics_buffer else None,
                latest_npu,
                self.system_metrics_buffer[-1] if self.system_metrics_buffer else None,
            )

        except Exception as e:
            self.logger.error(f"Error generating optimization recommendations: {e}")
            return []


# Global Phase 9 performance monitor instance
hardware_monitor = HardwarePerformanceMonitor()


# Convenience functions for easy integration
async def start_hardware_monitoring():
    """Start Phase 9 comprehensive performance monitoring"""
    return await hardware_monitor.start_monitoring()


async def stop_hardware_monitoring():
    """Stop Phase 9 performance monitoring"""
    await hardware_monitor.stop_monitoring()


def get_phase9_performance_dashboard() -> Dict[str, Any]:
    """Get Phase 9 performance dashboard"""
    return hardware_monitor.get_current_performance_dashboard()


def get_phase9_optimization_recommendations() -> List[Dict[str, Any]]:
    """Get Phase 9 performance optimization recommendations"""
    return hardware_monitor.get_performance_optimization_recommendations()


async def collect_phase9_metrics() -> Dict[str, Any]:
    """Collect all Phase 9 performance metrics once"""
    return await hardware_monitor.collect_all_metrics()


def add_phase9_alert_callback(callback):
    """Add callback for Phase 9 performance alerts"""
    hardware_monitor.add_alert_callback(callback)


if __name__ == "__main__":

    async def test_hardware_monitoring():
        """Test Phase 9 performance monitoring"""
        logger.info("Testing Phase 9 Performance Monitoring System...")

        # Collect metrics
        metrics = await hardware_monitor.collect_all_metrics()
        logger.info("Collected metrics: %s", json.dumps(metrics, indent=2, default=str))

        # Get dashboard
        dashboard = hardware_monitor.get_current_performance_dashboard()
        logger.info("Performance dashboard: %s", json.dumps(dashboard, indent=2, default=str))

        # Get recommendations
        recommendations = hardware_monitor.get_performance_optimization_recommendations()
        logger.info("Optimization recommendations: %s", json.dumps(recommendations, indent=2))

    # Run test
    run_or_schedule(test_hardware_monitoring())
