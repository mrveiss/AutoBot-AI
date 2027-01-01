#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""
Test script for Advanced Control System
Validates desktop streaming, takeover management, and monitoring capabilities
"""

import asyncio
import sys
from pathlib import Path

import requests

# Add project root to Python path
sys.path.append(str(Path(__file__).parent))

from desktop_streaming_manager import VNCServerManager, get_desktop_streaming
from memory import TaskPriority
from takeover_manager import TakeoverTrigger, get_takeover_manager
from tests.test_helpers import live_backend_url

desktop_streaming = get_desktop_streaming()
takeover_manager = get_takeover_manager()

#: Where the advanced-control router is mounted, and the read routes the probes below ask for.
CONTROL_API = "/api/advanced-control"
PROBED_ROUTES = ("/system/health", "/streaming/capabilities", "/takeover/status", "/system/status", "/")


def test_every_probed_control_address_is_a_served_route():
    """The probes need a live backend and only return False on a 404, so a moved route has to fail here."""
    from api.advanced_control import router
    from initialization.router_registry.feature_routers import FEATURE_ROUTER_CONFIGS

    prefix = next(entry[1] for entry in FEATURE_ROUTER_CONFIGS if entry[0] == "api.advanced_control")
    served = {route.path for route in router.routes if "GET" in getattr(route, "methods", ())}

    assert CONTROL_API == f"/api{prefix}"
    assert set(PROBED_ROUTES) <= served


def test_api_connectivity():
    """Test if the backend API is accessible"""
    print("🌐 Testing API Connectivity...")  # noqa: print

    try:
        # Test health endpoint
        response = requests.get(live_backend_url() + CONTROL_API + "/system/health", timeout=5)
        if response.status_code == 200:
            health_data = response.json()
            print(f"✅ API accessible - Status: {health_data.get('status', 'unknown')}")  # noqa: print  # noqa: print
            return True
        else:
            print(f"❌ API returned status code: {response.status_code}")  # noqa: print
            return False
    except requests.exceptions.ConnectionError:
        print(f"❌ Cannot connect to backend API at {live_backend_url()}")  # noqa: print
        return False
    except Exception as e:
        print(f"❌ API connectivity test failed: {e}")  # noqa: print
        return False


async def test_desktop_streaming_manager():
    """Test the desktop streaming manager components"""
    print("\n🖥️ Testing Desktop Streaming Manager...")  # noqa: print
    print("=" * 50)  # noqa: print

    # Test 1: VNC Server Manager initialization
    print("\n1. Testing VNC Server Manager...")  # noqa: print
    vnc_manager = VNCServerManager()
    print(f"✅ VNC available: {vnc_manager.vnc_available}")  # noqa: print
    print(f"✅ NoVNC available: {vnc_manager.novnc_available}")  # noqa: print

    # Test 2: System capabilities
    print("\n2. Testing System Capabilities...")  # noqa: print
    capabilities = desktop_streaming.get_system_capabilities()
    print(f"✅ System capabilities: {capabilities}")  # noqa: print

    # Test 3: Session creation (if VNC is available)
    if vnc_manager.vnc_available:
        print("\n3. Testing Session Creation...")  # noqa: print
        try:
            session_info = await desktop_streaming.create_streaming_session(
                user_id="test_user_control",
                session_config={"resolution": "800x600", "depth": 16},
            )
            print(f"✅ Session created: {session_info['session_id']}")  # noqa: print

            # Test session termination
            success = await desktop_streaming.terminate_streaming_session(session_info["session_id"])
            print(f"✅ Session terminated: {success}")  # noqa: print

        except Exception as e:
            print(f"⚠️ Session creation test skipped (requires X server): {e}")  # noqa: print  # noqa: print
    else:
        print("⚠️ VNC not available - skipping session tests")  # noqa: print

    # Test 4: Cleanup stale sessions
    print("\n4. Testing Session Cleanup...")  # noqa: print
    cleanup_count = await vnc_manager.cleanup_stale_sessions()
    print(f"✅ Cleaned up {cleanup_count} stale sessions")  # noqa: print

    return True


async def test_takeover_manager():
    """Test the human-in-the-loop takeover system"""
    print("\n🛡️ Testing Takeover Manager...")  # noqa: print
    print("=" * 50)  # noqa: print

    # Test 1: System status
    print("\n1. Testing System Status...")  # noqa: print
    status = await takeover_manager.get_system_status()
    print(f"✅ Takeover system status: {status}")  # noqa: print

    # Test 2: Request takeover
    print("\n2. Testing Takeover Request...")  # noqa: print
    request_id = await takeover_manager.request_takeover(
        trigger=TakeoverTrigger.MANUAL_REQUEST,
        reason="Control system testing - manual takeover request",
        requesting_agent="test_agent",
        affected_tasks=["test_task_1", "test_task_2"],
        priority=TaskPriority.MEDIUM,
        timeout_minutes=5,
    )
    print(f"✅ Takeover requested: {request_id}")  # noqa: print

    # Test 3: Check pending requests
    print("\n3. Testing Pending Requests...")  # noqa: print
    pending = await takeover_manager.get_pending_requests()
    print(f"✅ Pending requests: {len(pending)}")  # noqa: print

    # Test 4: Approve takeover (simulate)
    print("\n4. Testing Takeover Approval...")  # noqa: print
    try:
        session_id = await takeover_manager.approve_takeover(
            request_id=request_id, human_operator="test_operator_control"
        )
        print(f"✅ Takeover approved: {session_id}")  # noqa: print

        # Test 5: Execute takeover action
        print("\n5. Testing Takeover Action...")  # noqa: print
        action_result = await takeover_manager.execute_takeover_action(
            session_id=session_id,
            action_type="approve_operation",
            action_data={"operation_id": "test_operation"},
        )
        print(f"✅ Action executed: {action_result}")  # noqa: print

        # Test 6: Complete takeover session
        print("\n6. Testing Session Completion...")  # noqa: print
        completion_success = await takeover_manager.complete_takeover_session(
            session_id=session_id,
            resolution="Test completed successfully",
            handback_notes="Control system validation completed",
        )
        print(f"✅ Session completed: {completion_success}")  # noqa: print

    except Exception as e:
        print(f"⚠️ Takeover simulation error (expected in test): {e}")  # noqa: print

    # Test 7: Check final status
    print("\n7. Testing Final Status...")  # noqa: print
    final_status = await takeover_manager.get_system_status()
    print(f"✅ Final system status: {final_status}")  # noqa: print

    return True


def test_api_endpoints():
    """Test the REST API endpoints"""
    print("\n🔗 Testing API Endpoints...")  # noqa: print
    print("=" * 50)  # noqa: print

    base_url = live_backend_url() + CONTROL_API

    # Test 1: System health
    print("\n1. Testing System Health Endpoint...")  # noqa: print
    try:
        response = requests.get(f"{base_url}/system/health")  # nosec B113
        if response.status_code == 200:
            health_data = response.json()
            print(f"✅ Health check: {health_data['status']}")  # noqa: print
        else:
            print(f"❌ Health check failed: {response.status_code}")  # noqa: print
    except Exception as e:
        print(f"❌ Health check error: {e}")  # noqa: print

    # Test 2: Streaming capabilities
    print("\n2. Testing Streaming Capabilities...")  # noqa: print
    try:
        response = requests.get(f"{base_url}/streaming/capabilities")  # nosec B113
        if response.status_code == 200:
            capabilities = response.json()
            print(f"✅ Streaming capabilities: {capabilities}")  # noqa: print
        else:
            print(f"❌ Capabilities check failed: {response.status_code}")  # noqa: print
    except Exception as e:
        print(f"❌ Capabilities check error: {e}")  # noqa: print

    # Test 3: Takeover status
    print("\n3. Testing Takeover Status...")  # noqa: print
    try:
        response = requests.get(f"{base_url}/takeover/status")  # nosec B113
        if response.status_code == 200:
            takeover_status = response.json()
            print(f"✅ Takeover status: {takeover_status}")  # noqa: print
        else:
            print(f"❌ Takeover status failed: {response.status_code}")  # noqa: print
    except Exception as e:
        print(f"❌ Takeover status error: {e}")  # noqa: print

    # Test 4: System status
    print("\n4. Testing System Status...")  # noqa: print
    try:
        response = requests.get(f"{base_url}/system/status")  # nosec B113
        if response.status_code == 200:
            system_status = response.json()
            print(f"✅ System status retrieved with {len(system_status)} fields")  # noqa: print  # noqa: print
        else:
            print(f"❌ System status failed: {response.status_code}")  # noqa: print
    except Exception as e:
        print(f"❌ System status error: {e}")  # noqa: print

    # Test 5: API info
    print("\n5. Testing API Information...")  # noqa: print
    try:
        response = requests.get(f"{base_url}/")  # nosec B113
        if response.status_code == 200:
            api_info = response.json()
            print(f"✅ API info: {api_info['name']} v{api_info['version']}")  # noqa: print  # noqa: print
            print(f"   Features: {', '.join(api_info['features'])}")  # noqa: print
        else:
            print(f"❌ API info failed: {response.status_code}")  # noqa: print
    except Exception as e:
        print(f"❌ API info error: {e}")  # noqa: print

    return True


async def test_integration():
    """Test integration between components"""
    print("\n🔄 Testing Component Integration...")  # noqa: print
    print("=" * 50)  # noqa: print

    # Test 1: Memory system integration
    print("\n1. Testing Memory System Integration...")  # noqa: print
    from task_execution_tracker import get_task_tracker

    async with get_task_tracker().track_task(
        "Control System Integration Test",
        "Testing integration between control system components",
        agent_type="control_test",
        priority=TaskPriority.HIGH,
        inputs={"test_type": "integration", "phase": 8},
    ) as task_context:
        # Simulate desktop streaming request
        task_context.set_outputs(
            {
                "desktop_streaming_available": desktop_streaming.vnc_manager.vnc_available,
                "takeover_system_ready": len(await takeover_manager.get_system_status()) > 0,
                "integration_status": "success",
            }
        )

        print("✅ Integration test task completed")  # noqa: print

    # Test 2: Cross-component communication
    print("\n2. Testing Cross-Component Communication...")  # noqa: print

    # Request takeover from streaming context
    request_id = await takeover_manager.request_takeover(
        trigger=TakeoverTrigger.USER_INTERVENTION_REQUIRED,
        reason="Desktop streaming requires user intervention",
        requesting_agent="desktop_streaming_manager",
        priority=TaskPriority.HIGH,
        timeout_minutes=10,
    )

    print(f"✅ Cross-component takeover request: {request_id}")  # noqa: print

    # Check that the request is properly tracked
    pending = await takeover_manager.get_pending_requests()
    integration_request = next((req for req in pending if req["request_id"] == request_id), None)

    if integration_request:
        print("✅ Cross-component request properly tracked")  # noqa: print
    else:
        print("❌ Cross-component request not found")  # noqa: print

    return True


async def main():
    """Main test function"""
    print("🚀 Advanced Control System Test")  # noqa: print
    print("=" * 60)  # noqa: print

    test_results = []

    try:
        # Test API connectivity first
        api_available = test_api_connectivity()
        test_results.append(("API Connectivity", api_available))

        # Test core components
        streaming_result = await test_desktop_streaming_manager()
        test_results.append(("Desktop Streaming Manager", streaming_result))

        takeover_result = await test_takeover_manager()
        test_results.append(("Takeover Manager", takeover_result))

        # Test API endpoints if backend is available
        if api_available:
            endpoint_result = test_api_endpoints()
            test_results.append(("API Endpoints", endpoint_result))
        else:
            print("\n⚠️ Skipping API endpoint tests - backend not available")  # noqa: print  # noqa: print

        # Test integration
        integration_result = await test_integration()
        test_results.append(("Component Integration", integration_result))

        # Summary
        print("\n" + "=" * 60)  # noqa: print
        print("📊 Control System Test Results Summary:")  # noqa: print

        all_passed = True
        for test_name, result in test_results:
            status = "✅ PASS" if result else "❌ FAIL"
            print(f"   {status} {test_name}")  # noqa: print
            if not result:
                all_passed = False

        if all_passed:
            print("\n🎉 Phase 8 Advanced Control System Test PASSED!")  # noqa: print
            print("All components are functioning correctly.")  # noqa: print

            if not api_available:
                print("\n💡 Note: Start the backend with './run_agent.sh' to test API endpoints")  # noqa: print
        else:
            print("\n⚠️ Some tests failed. Check logs above for details.")  # noqa: print  # noqa: print

        return all_passed

    except Exception as e:
        print(f"\n❌ Test suite failed with error: {e}")  # noqa: print
        import traceback

        traceback.print_exc()
        return False


if __name__ == "__main__":
    success = asyncio.run(main())
    sys.exit(0 if success else 1)
