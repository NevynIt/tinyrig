# TinyRig progress

- Phases 1–2. Compiled role definitions, permissions, and procedure selection. Connected the native App Server to persistent logical seats and message delivery.
- Phases 3–5. Implemented the authorized backlog, watchdog, safe context rotation, budget pacing, authenticated Inbox, and terminal service. Added the reusable factory and Label Line demo.
- Phase 6. All 32 release tests passed with the native protocol probe enabled, and all 3 demo baseline tests passed. The authenticated smoke exercised Inbox, peer messaging, scoped writes, context handover, and exact-thread resumption. Verified wheel packaging, installed service startup and shutdown, and the systemd unit syntax.
- The development host does not support the native shell namespaces Codex needs. Desktop attachment remains unverified. The README and operations guide document deployment and reproduction.
