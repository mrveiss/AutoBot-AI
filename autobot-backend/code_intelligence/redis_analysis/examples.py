# Copyright 2025-2027 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Example code the Redis findings show as the better form."""


def pipeline_example(op_type: str) -> str:
    """Generate optimized pipeline code."""
    if op_type == "get":
        return """# Optimized with pipeline
async with redis.pipeline() as pipe:
    for key in keys:
        pipe.get(key)
    results = await pipe.execute()

# Or use MGET for simple gets:
# results = await redis.mget(keys)"""
    else:
        return """# Optimized with pipeline
async with redis.pipeline() as pipe:
    for key, value in items:
        pipe.set(key, value)
    await pipe.execute()

# Or use MSET for simple sets:
# await redis.mset(mapping)"""


def loop_example(op_type: str) -> str:
    """Generate optimized code for loop operations."""
    return f"""# Before (O(N) network calls):
# for item in items:
#     result = await redis.{op_type}(...)

# After (O(1) network calls):
async with redis.pipeline() as pipe:
    for item in items:
        pipe.{op_type}(...)
    results = await pipe.execute()"""


def lua_example() -> str:
    """Generate Lua script example for read-modify-write."""
    return '''# Lua script for atomic read-modify-write
LUA_SCRIPT = """
local current = redis.call('GET', KEYS[1])
-- Modify value here
local new_value = current .. '_modified'
redis.call('SET', KEYS[1], new_value)
return new_value
"""

# Execute atomically
result = await redis.eval(LUA_SCRIPT, 1, key)'''


def stampede_example() -> str:
    """Generate cache stampede protection code."""
    return """# Protected cache access with lock
async def get_with_lock(redis, key, compute_fn, ttl=300):
    value = await redis.get(key)
    if value is not None:
        return value

    lock_key = f"lock:{key}"
    async with redis.lock(lock_key, timeout=10):
        # Double-check after acquiring lock
        value = await redis.get(key)
        if value is not None:
            return value

        # Compute and cache
        value = await compute_fn()
        await redis.set(key, value, ex=ttl)
        return value"""
