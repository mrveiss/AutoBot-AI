# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Lua scripts that keep writer provenance consistent under concurrency (#23904).

Each reads and changes one document in one step, as ``entity_upsert.CLAIM_AND_WRITE_LUA`` does,
so no write by another chat can fall between a check and the change that rests on it. None
re-encodes an array it read: an empty Lua table would come back as ``{}``, so members are
removed with ``JSON.ARRPOP``.
"""

#: KEYS[1] entity document; ARGV[1] the writing chat, or '' for a writer that is not a chat.
#: Returns 1 when the write is noted, 0 when the entity is gone or being deleted.
RECORD_WRITER_LUA = """
local raw = redis.call('JSON.GET', KEYS[1])
if not raw then return 0 end
local meta = cjson.decode(raw).metadata
if redis.call('JSON.TYPE', KEYS[1], '$.metadata')[1] ~= 'object' then
    redis.call('JSON.SET', KEYS[1], '$.metadata', '{"shared_writers": true}')
    return 1
end
if type(meta.deleting) == 'string' then return 0 end
local chat, writers = ARGV[1], meta.writer_chats
if writers == cjson.null then writers = nil end
-- asked of the store: a decoded {} and [] are the same empty table
local listed = redis.call('JSON.TYPE', KEYS[1], '$.metadata.writer_chats')[1] == 'array'
if chat ~= '' and listed then
    for _, writer in ipairs(writers) do
        if writer == chat then return 1 end
    end
    redis.call('JSON.ARRAPPEND', KEYS[1], '$.metadata.writer_chats', cjson.encode(chat))
elseif chat == '' or writers ~= nil or meta.session_id ~= chat then
    redis.call('JSON.SET', KEYS[1], '$.metadata.shared_writers', 'true')
end
return 1
"""

#: KEYS[1] entity document, KEYS[2] its name index, KEYS[3] the chat's set of kept entity ids;
#: ARGV[1] the deleted chat, ARGV[2] the entity id, ARGV[3] types whose ``session_id`` alone proves one
#: writer, ARGV[4] types never removed (JSON lists), ARGV[5] seconds the kept set lives.
#: Returns 'remove' once the entity is claimed for deletion (no write is accepted on it from then on,
#: and a retry gets 'remove' again), 'kept' when it stays without the reference, else 'none'.
RELEASE_ENTITY_LUA = """
local raw = redis.call('JSON.GET', KEYS[1])
if not raw then return 'none' end
local doc, chat = cjson.decode(raw), ARGV[1]
local meta = doc.metadata
if type(meta) ~= 'table' then return 'none' end
if meta.deleting == chat then return 'remove' end
if type(meta.deleting) == 'string' then return 'none' end
local writers = meta.writer_chats
if writers == cjson.null then writers = nil end
local listed = redis.call('JSON.TYPE', KEYS[1], '$.metadata.writer_chats')[1] == 'array'
local named, only = false, false
if listed then
    only = #writers > 0
    for _, writer in ipairs(writers) do
        if writer == chat then named = true else only = false end
    end
end
if not (named or writers == chat or meta.session_id == chat) then return 'none' end
local kind = string.lower(tostring(doc.type))
local own, never = false, false
for _, name in ipairs(cjson.decode(ARGV[3])) do own = own or name == kind end
for _, name in ipairs(cjson.decode(ARGV[4])) do never = never or name == kind end
local sole = (listed and only) or (writers == nil and own and meta.session_id == chat)
if sole and not never and meta.shared_writers ~= true then
    redis.call('JSON.SET', KEYS[1], '$.metadata.deleting', cjson.encode(chat))
    if redis.call('GET', KEYS[2]) == ARGV[2] then redis.call('DEL', KEYS[2]) end
    return 'remove'
end
local successor = cjson.null
if listed then
    for i = #writers, 1, -1 do
        if writers[i] == chat then
            redis.call('JSON.ARRPOP', KEYS[1], '$.metadata.writer_chats', i - 1)
        else
            successor = writers[i]
        end
    end
end
if meta.session_id == chat then
    redis.call('JSON.SET', KEYS[1], '$.metadata.session_id', cjson.encode(successor))
end
-- remembered in the same step: a repeated delete no longer finds this entity by the chat
redis.call('SADD', KEYS[3], ARGV[2])
redis.call('EXPIRE', KEYS[3], ARGV[5])
return 'kept'
"""

#: KEYS[1] one adjacency list; ARGV[1] a JSON list of matchers. A relation is removed when every field
#: of one matcher equals its own (``chat`` matches ``metadata.session_id``). Returns how many went.
DROP_RELATIONS_LUA = """
local raw = redis.call('JSON.GET', KEYS[1])
if not raw then return 0 end
local relations, dropped = cjson.decode(raw).relations, 0
if type(relations) ~= 'table' then return 0 end
local matchers = cjson.decode(ARGV[1])
for i = #relations, 1, -1 do
    local relation = relations[i]
    for _, matcher in ipairs(matchers) do
        local same = true
        for field, wanted in pairs(matcher) do
            local found = relation[field]
            if field == 'chat' then
                found = type(relation.metadata) == 'table' and relation.metadata.session_id
            end
            same = same and found == wanted
        end
        if same then
            redis.call('JSON.ARRPOP', KEYS[1], '$.relations', i - 1)
            dropped = dropped + 1
            break
        end
    end
end
return dropped
"""
