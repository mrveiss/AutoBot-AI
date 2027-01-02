---
type: refactor
scope: redis
issue: 22825
---
More hand-written copies of the "decode a Redis reply if it is bytes" code now call `decode_redis_value`, and the guard now also rejects the copies that test for `(bytes, bytearray)`. No behaviour change is intended. Some copies remain, in files held by open pull requests, in files at their size ceiling, and in one over-long function.
