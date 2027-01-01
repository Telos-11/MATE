---
name: mate-sqlite-schema
description: Design a repeatable SQLite schema for a new local service.
---

Check every field name against the JSON contract. Use integer primary keys, required text and the exact initial status as its SQL default. Ensure a second startup leaves existing rows intact. Avoid unrequested unique constraints on names.
