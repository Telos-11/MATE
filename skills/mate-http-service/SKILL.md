---
name: mate-http-service
description: Build a small HTTP API against an existing storage and client contract.
---

Follow each write from validated JSON to one persisted change. Reject blank required text, malformed fields and invalid IDs with a JSON 4xx. Check affected rows on update and delete. Return 404 for a missing ID before converting any result. Keep reads and writes on the same database path.
