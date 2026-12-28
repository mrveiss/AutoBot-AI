# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What ``npu_performance_measurement.py`` does with its results: compare, recommend, save and print."""

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from autobot_shared.logging_manager import get_llm_logger

logger = get_llm_logger("npu_performance_measurement")


def _compute_device_comparison(
    cpu_perf: Dict,
    gpu_perf: Dict,
    npu_perf: Dict,
) -> Dict[str, Dict]:
    """Compute device performance and speedup analysis.

    Helper for _analyze_performance_comparison (#825).
    """
    device_performance = {
        "cpu_avg_ms": cpu_perf.get("avg_single_text_ms", 0),
        "gpu_avg_ms": gpu_perf.get("avg_single_text_ms", 0),
        "npu_avg_ms": npu_perf.get("avg_single_time_ms", 0),
    }

    cpu_time = cpu_perf.get("avg_single_text_ms", 1)
    gpu_time = gpu_perf.get("avg_single_text_ms", 1)
    npu_time = npu_perf.get("avg_single_time_ms", 1)

    speedup_analysis = {
        "gpu_vs_cpu_speedup": (cpu_time / gpu_time if gpu_time > 0 else 0),
        "npu_vs_cpu_speedup": (cpu_time / npu_time if npu_time > 0 else 0),
        "npu_vs_gpu_speedup": (gpu_time / npu_time if npu_time > 0 else 0),
    }

    return {
        "device_performance": device_performance,
        "speedup_analysis": speedup_analysis,
    }


def _compute_efficiency_metrics(
    search_performance: Dict,
) -> Dict[str, Any]:
    """Compute efficiency metrics from search configuration results.

    Helper for _analyze_performance_comparison (#825).
    """
    config_times = {}
    for config_name, config_data in search_performance.items():
        if "avg_total_time_ms" in config_data:
            config_times[config_name] = config_data["avg_total_time_ms"]

    if not config_times:
        return {}

    return {
        "configuration_performance": config_times,
        "best_configuration": min(config_times.keys(), key=lambda k: config_times[k]),
        "worst_configuration": max(config_times.keys(), key=lambda k: config_times[k]),
    }


async def _analyze_performance_comparison(benchmark_results: Dict[str, Any]) -> Dict[str, Any]:
    """Analyze performance comparisons between configurations."""
    comparison = {
        "device_performance": {},
        "speedup_analysis": {},
        "efficiency_metrics": {},
        "hardware_utilization": {},
    }

    try:
        hardware_baseline = benchmark_results.get("hardware_baseline", {})
        npu_worker = benchmark_results.get("npu_worker_tests", {})
        semantic_search = benchmark_results.get("semantic_search_tests", {})

        cpu_perf = hardware_baseline.get("cpu_embedding_performance", {}).get("average_performance", {})
        gpu_perf = hardware_baseline.get("gpu_embedding_performance", {}).get("average_performance", {})
        npu_perf = npu_worker.get("embedding_generation", {}).get("performance_metrics", {})

        if cpu_perf and gpu_perf and npu_perf:
            device_data = _compute_device_comparison(
                cpu_perf,
                gpu_perf,
                npu_perf,
            )
            comparison.update(device_data)

        search_performance = semantic_search.get("search_performance", {})
        if search_performance:
            comparison["efficiency_metrics"] = _compute_efficiency_metrics(search_performance)

        comparison["hardware_utilization"] = _build_hardware_utilization(
            hardware_baseline,
            npu_worker,
        )

    except Exception as e:
        logger.error("Performance comparison analysis failed: %s", e)
        comparison["error"] = str(e)

    return comparison


def _build_hardware_utilization(
    hardware_baseline: Dict,
    npu_worker: Dict,
) -> Dict[str, Any]:
    """Build hardware utilization summary dict.

    Helper for _analyze_performance_comparison (#825).
    """
    hardware_info = hardware_baseline.get("cpu_info", {})
    gpu_info = hardware_baseline.get("gpu_info", {})

    return {
        "cpu_cores_available": hardware_info.get("cpu_count_logical", 0),
        "cpu_utilization_during_test": hardware_info.get("cpu_percent", 0),
        "gpu_available": gpu_info.get("gpu_available", False),
        "gpu_memory_total_gb": gpu_info.get("gpu_memory_total_gb", 0),
        "npu_worker_available": npu_worker.get("connectivity", {}).get("success", False),
        "npu_available": npu_worker.get("health_check", {}).get("npu_available", False),
    }


def _get_npu_availability_recs(
    npu_worker: Dict,
) -> List[str]:
    """Generate NPU availability recommendations.

    Helper for _generate_recommendations (#825).
    """
    npu_available = npu_worker.get("health_check", {}).get("npu_available", False)
    npu_connected = npu_worker.get("connectivity", {}).get("success", False)

    if not npu_connected:
        return [
            "CRITICAL: NPU Worker not accessible"
            " - verify that its host is running"
            " and NPU Worker service is started"
        ]
    if not npu_available:
        return ["NPU hardware not available" " - install Intel NPU drivers and OpenVINO" " for optimal performance"]
    return ["NPU Worker is operational" " - NPU acceleration is available"]


def _get_speedup_recs(speedup: Dict) -> List[str]:
    """Generate speedup-based recommendations.

    Helper for _generate_recommendations (#825).
    """
    recs = []
    npu_vs_cpu = speedup.get("npu_vs_cpu_speedup", 0)
    npu_vs_gpu = speedup.get("npu_vs_gpu_speedup", 0)

    if npu_vs_cpu > 5:
        recs.append(f"Excellent NPU performance: {npu_vs_cpu:.1f}x" " faster than CPU - route lightweight tasks to NPU")
    elif npu_vs_cpu > 2:
        recs.append(f"Good NPU performance: {npu_vs_cpu:.1f}x" " faster than CPU - optimize NPU utilization")
    elif npu_vs_cpu < 1:
        recs.append("NPU performance suboptimal" " - check NPU optimization settings" " and model quantization")

    if npu_vs_gpu > 1.5:
        recs.append(
            f"NPU outperforms GPU for embedding tasks" f" ({npu_vs_gpu:.1f}x)" " - prioritize NPU for semantic search"
        )
    elif npu_vs_gpu < 0.7:
        recs.append("GPU outperforms NPU for these tasks" " - consider GPU-first routing strategy")

    return recs


def _get_hardware_util_recs(
    hardware_util: Dict,
) -> List[str]:
    """Generate hardware utilization recommendations.

    Helper for _generate_recommendations (#825).
    """
    recs = []
    cpu_cores = hardware_util.get("cpu_cores_available", 0)
    gpu_available = hardware_util.get("gpu_available", False)

    if cpu_cores >= 16:
        recs.append(f"High-core CPU detected ({cpu_cores} cores)" " - optimize parallel processing and batch sizes")

    if gpu_available:
        gpu_memory = hardware_util.get("gpu_memory_total_gb", 0)
        if gpu_memory >= 8:
            recs.append(f"High-memory GPU available ({gpu_memory}GB)" " - optimize for large batch processing")

    return recs


async def _generate_recommendations(benchmark_results: Dict[str, Any]) -> List[str]:
    """Generate optimization recommendations based on benchmarks."""
    recommendations = []

    try:
        comparison = benchmark_results.get("performance_comparison", {})
        npu_worker = benchmark_results.get("npu_worker_tests", {})

        recommendations.extend(_get_npu_availability_recs(npu_worker))

        speedup = comparison.get("speedup_analysis", {})
        if speedup:
            recommendations.extend(_get_speedup_recs(speedup))

        hardware_util = comparison.get("hardware_utilization", {})
        if hardware_util:
            recommendations.extend(_get_hardware_util_recs(hardware_util))

        efficiency = comparison.get("efficiency_metrics", {})
        if efficiency:
            best_config = efficiency.get("best_configuration")
            if best_config:
                recommendations.append(
                    f"Optimal configuration identified:" f" {best_config}" " - use this for production workloads"
                )

        if not recommendations:
            recommendations.append(
                "System performance analysis incomplete" " - run full benchmark for detailed" " recommendations"
            )

        recommendations.append("Monitor hardware utilization during production" " workloads for ongoing optimization")
        recommendations.append("Consider workload-specific optimization" " (latency vs throughput vs quality)")

    except Exception as e:
        logger.error("Recommendation generation failed: %s", e)
        recommendations.append(f"Recommendation generation failed: {e}")

    return recommendations


def save_results(
    results: Dict[str, Any],
    filename: str = None,
):
    """Save benchmark results to file."""
    if filename is None:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"npu_performance_results_{timestamp}.json"

    results_dir = Path(__file__).parent.parent.parent / "reports" / "performance"
    results_dir.mkdir(parents=True, exist_ok=True)

    results_path = results_dir / filename

    try:
        with open(results_path, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=2, default=str)

        logger.info("Results saved to: %s", results_path)
        return str(results_path)

    except Exception as e:
        logger.error("Failed to save results: %s", e)
        return None


def _log_hardware_summary(results: Dict[str, Any]):
    """Log hardware configuration section of summary.

    Helper for print_perf_summary (#825).
    """
    hardware = results.get("hardware_baseline", {})
    cpu_info = hardware.get("cpu_info", {})
    gpu_info = hardware.get("gpu_info", {})

    logger.info("\nHARDWARE CONFIGURATION:")
    logger.info("   CPU Cores: %s", cpu_info.get("cpu_count_logical", "Unknown"))
    logger.info("   Memory: %s GB", cpu_info.get("memory_total_gb", "Unknown"))
    logger.info("   GPU Available: %s", gpu_info.get("gpu_available", False))
    if gpu_info.get("gpu_available"):
        logger.info("   GPU: %s", gpu_info.get("gpu_name", "Unknown"))
        logger.info(
            "   GPU Memory: %s GB",
            gpu_info.get("gpu_memory_total_gb", "Unknown"),
        )


def _log_npu_and_comparison_summary(results: Dict[str, Any]):
    """Log NPU status and performance comparison summary.

    Helper for print_perf_summary (#825).
    """
    npu_worker = results.get("npu_worker_tests", {})
    logger.info("\nNPU WORKER STATUS:")
    connectivity = npu_worker.get("connectivity", {})
    logger.info("   Connected: %s", connectivity.get("success", False))
    if connectivity.get("success"):
        health = npu_worker.get("health_check", {})
        logger.info(
            "   NPU Available: %s",
            health.get("npu_available", False),
        )
        logger.info(
            "   Response Time: %.2fms",
            connectivity.get("response_time_ms", 0),
        )

    comparison = results.get("performance_comparison", {})
    logger.info("\nPERFORMANCE COMPARISON:")
    device_perf = comparison.get("device_performance", {})
    if device_perf:
        logger.info(
            "   CPU Embedding: %.2fms",
            device_perf.get("cpu_avg_ms", 0),
        )
        logger.info(
            "   GPU Embedding: %.2fms",
            device_perf.get("gpu_avg_ms", 0),
        )
        logger.info(
            "   NPU Embedding: %.2fms",
            device_perf.get("npu_avg_ms", 0),
        )

    speedup = comparison.get("speedup_analysis", {})
    if speedup:
        logger.info("\nSPEEDUP FACTORS:")
        logger.info(
            "   NPU vs CPU: %.1fx",
            speedup.get("npu_vs_cpu_speedup", 0),
        )
        logger.info(
            "   NPU vs GPU: %.1fx",
            speedup.get("npu_vs_gpu_speedup", 0),
        )
        logger.info(
            "   GPU vs CPU: %.1fx",
            speedup.get("gpu_vs_cpu_speedup", 0),
        )


def print_perf_summary(results: Dict[str, Any]):
    """Print a summary of benchmark results."""
    logger.info("\n" + "=" * 80)
    logger.info("NPU SEMANTIC SEARCH PERFORMANCE BENCHMARK RESULTS")
    logger.info("=" * 80)

    _log_hardware_summary(results)
    _log_npu_and_comparison_summary(results)

    recommendations = results.get("recommendations", [])
    logger.info("\nOPTIMIZATION RECOMMENDATIONS:")
    for i, rec in enumerate(recommendations[:5], 1):
        logger.info("   %d. %s", i, rec)

    logger.info("\n" + "=" * 80)
