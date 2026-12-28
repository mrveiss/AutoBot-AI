#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0

# File Upload Functionality Test Script
# Tests the improved file upload capabilities in FileBrowser component

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../lib/ssot-config.sh" || {
    echo "FATAL: ${SCRIPT_DIR}/../lib/ssot-config.sh could not be sourced -- refusing to run on hardcoded config fallbacks (#14172)" >&2
    exit 1
}

echo "🧪 File Upload Direct Testing"
echo "============================="

# Check if frontend and backend are running
echo "📡 Checking system status..."

# Check frontend (Vue app)
FRONTEND_STATUS=$(curl -s -o /dev/null -w "%{http_code}" http://localhost:${AUTOBOT_FRONTEND_PORT} 2>/dev/null || echo "000")
if [ "$FRONTEND_STATUS" != "200" ]; then
    echo "❌ Frontend not accessible at http://localhost:${AUTOBOT_FRONTEND_PORT} (status: $FRONTEND_STATUS)"
    echo "   Please start the frontend with 'npm run dev' in autobot-slm-frontend/"
    echo ""
fi

# Check backend API
BACKEND_STATUS=$(curl -s -o /dev/null -w "%{http_code}" http://localhost:${AUTOBOT_BACKEND_PORT}/api/system/health 2>/dev/null || echo "000")
if [ "$BACKEND_STATUS" != "200" ]; then
    echo "❌ Backend not accessible at http://localhost:${AUTOBOT_BACKEND_PORT} (status: $BACKEND_STATUS)"
    echo "   Please start the backend with './run_agent.sh' or 'python main.py'"
    echo ""
fi

# Check file upload API specifically
FILE_API_STATUS=$(curl -s -o /dev/null -w "%{http_code}" http://localhost:${AUTOBOT_BACKEND_PORT}/api/files/stats 2>/dev/null || echo "000")
if [ "$FILE_API_STATUS" != "200" ]; then
    echo "❌ File API not accessible at http://localhost:${AUTOBOT_BACKEND_PORT}/api/files/ (status: $FILE_API_STATUS)"
    echo "   File upload backend may not be properly initialized"
    echo ""
else
    echo "✅ File upload API is accessible"
    echo ""
fi

# If both are running, run the specific file upload test
if [ "$FRONTEND_STATUS" = "200" ] && [ "$BACKEND_STATUS" = "200" ]; then
    echo "✅ Both frontend and backend are accessible"
    echo ""
    echo "🎯 Testing file upload functionality..."
    echo ""

    # Test the file upload API directly first
    echo "🔧 Testing file upload API directly..."

    # The upload needs a login: the token that POST /api/auth/login returns (#23767)
    if [ -z "${AUTOBOT_TEST_TOKEN:-}" ]; then
        echo "❌ Set AUTOBOT_TEST_TOKEN to a login token of the backend under test"
        exit 1
    fi

    # Create a test file
    TEST_FILE="/tmp/autobot_upload_test.txt"
    echo "This is a test file for AutoBot file upload validation." > "$TEST_FILE"
    echo "Created: $(date)" >> "$TEST_FILE"
    echo "Purpose: Validate file upload API functionality" >> "$TEST_FILE"

    # Test file upload via curl
    UPLOAD_RESPONSE=$(curl -s -w "\nHTTP_STATUS:%{http_code}" \
        -H @<(printf 'Authorization: Bearer %s' "$AUTOBOT_TEST_TOKEN") \
        -F "file=@$TEST_FILE" \
        -F "path=" \
        http://localhost:${AUTOBOT_BACKEND_PORT}/api/files/upload 2>/dev/null)

    HTTP_STATUS=$(echo "$UPLOAD_RESPONSE" | grep "HTTP_STATUS:" | cut -d: -f2)
    UPLOAD_BODY=$(echo "$UPLOAD_RESPONSE" | grep -v "HTTP_STATUS:")

    if [ "$HTTP_STATUS" = "200" ]; then
        echo "✅ Direct API upload test PASSED"
        echo "   Response: $UPLOAD_BODY"
        echo ""
    else
        echo "❌ Direct API upload test FAILED (status: $HTTP_STATUS)"
        echo "   Response: $UPLOAD_BODY"
        echo ""
    fi

    # Clean up test file
    rm -f "$TEST_FILE"

    echo "🎭 Running Playwright file upload tests..."
    echo ""

    cd autobot-slm-frontend

    # Run the specific file upload test
    npx playwright test tests/gui/test_file_upload_functionality.js --headed --workers=1 --timeout=60000

    RESULT=$?

    if [ $RESULT -eq 0 ]; then
        echo ""
        echo "✅ File upload functionality tests PASSED"
        echo "   All file upload improvements are working correctly"
    else
        echo ""
        echo "❌ File upload functionality tests FAILED"
        echo "   There may be issues with the file upload improvements"
    fi

    cd ..
else
    echo "🚫 Cannot run test - system components not fully available"
    echo ""
    echo "To test the file upload improvements:"
    echo "1. Start the backend: ./run_agent.sh"
    echo "2. Start the frontend: cd autobot-slm-frontend && npm run dev"
    echo "3. Re-run this test script"
fi

echo ""
echo "📋 File Upload Improvements Summary:"
echo "• Added visible file input with drag & drop UI"
echo "• Enhanced error handling for different file types and sizes"
echo "• Improved accessibility with proper ARIA labels and keyboard navigation"
echo "• Added data-testid attributes for reliable automated testing"
echo "• Maintained backward compatibility with hidden file input"
echo "• Integrated with existing backend file upload API (/api/files/upload)"
echo "• Added proper permission handling with user role headers"
echo "• Enhanced user feedback with detailed error messages"

echo ""
echo "🧪 Available File Upload Methods:"
echo "1. Button Click → Opens file dialog"
echo "2. Visible Input → Direct file selection"
echo "3. Drag & Drop → Visual drop zone (UI ready)"
echo "4. Programmatic → setInputFiles() for automated testing"

echo ""
echo "✨ Testing Commands:"
echo "• Full test suite: ./scripts/testing/test_file_upload.sh"
echo "• Playwright only: cd autobot-slm-frontend && npx playwright test tests/gui/test_file_upload_functionality.js"
echo "• Manual testing: Open file browser in AutoBot frontend and try uploading files"
