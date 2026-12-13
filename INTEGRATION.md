# Module integration

- `DataStore(bundled,cache)` reads validated Tencent envelopes. `heroes/augments/items/hero_rank/augment_rank/hero_detail(id)` return dictionaries with fractional rates and None for missing values. `metadata('hero_'+id)` gives resource provenance. The desktop calls `update(cancel, progress, deadline=..., priority_hero=...)` with an absolute monotonic deadline and a fresh event for each job. It reuses verified same-day hero details, fetches up to four resources concurrently and serializes commits. The offline snapshot builder omits the deadline and uses the slower single-request client.
- `recommend(store,hero_id,ids)` returns same-order rows with tier/rank/rank_scope/pick, separately scoped overall_win, dates and preferred. No invented scores or hero-specific win rates.
- `GameClient.poll()` is local GET-only; credentials remain in memory. `GameState` identifies phase/hero/team/session/mode/install.
- `BuildWriter(state_dir).write(game_root,hero,detail)` returns status and files independently of `shop_verified=False`. Manifest plus content hash govern ownership, replacement and cleanup.
- `RecognitionEngine` owns the MIT-derived detector. `FrameContext`, `ResultGate`, `VisualGuard` reject stale sessions/geometries/frames and revoke changed columns. `VisionLoop` captures independently of OCR and tags GUI events with authoritative visual revisions.
- `MainWindow`, `CardOverlay`, `DetailOverlay` display local data. Capture and placement use physical Win32 coordinates; F7 is a configurable registered hotkey without input hooks.
- `Controller` coordinates read-only LCU, per-hero shop preparation, update pause/resume and foreground-only capture. `main.py` is the desktop/diagnostic entrypoint; `launcher.py` is the PyInstaller entry.

No original Huya binary, original AramHex runtime/data store, browser, remote AI or third-party data endpoint is included.
