# FaceVault Codebase Remediation Roadmap

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this roadmap plan-by-plan. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Coordinate the approved library completion and the remaining integrity, transport, cleanup, and release work without duplicating implementation instructions.

**Architecture:** Execute six review gates in order. The existing library plan owns media-location behavior; four focused plans own the review findings outside that scope. No later gate may hide a failure from an earlier gate.

**Tech Stack:** Python 3.10, SQLAlchemy/SQLite, gRPC, WinUI 3/.NET 8, pytest, xUnit, GitNexus.

**Spec:** `docs/superpowers/specs/2026-08-24-codebase-remediation-design.md`

## Global Constraints

- Never run automated work against the real media library.
- Run GitNexus upstream impact before editing every production symbol; stop and warn on HIGH or CRITICAL.
- Run `detect_changes()` before every commit.
- One SHA-256 hash is one logical `Photo`; multi-person media has full physical copies.
- `DoNot_Scan` is never enumerated or mutated.
- Do not reintroduce Windows Service/watcher support or third-party gRPC clients.

---

### Gate 1: Complete the existing library plan

**Plan:** `docs/superpowers/plans/2026-08-13-library-completion.md`

- [ ] Finish its Tasks 1–9 in order, beginning with the currently staged Task-1 files.
- [ ] Require zero backend failures before its Task 2 migration work begins.
- [ ] Record the final commit from that plan in the remediation acceptance notes.

### Gate 2: Repair backend integrity

**Plan:** `docs/superpowers/plans/2026-08-24-transaction-recognition-integrity.md`

- [ ] Make Undo and allocation recovery compensate filesystem changes on commit failure.
- [ ] Keep exemplar vectors and face IDs paired.
- [ ] Enforce mutation invariants and refinement single-flight behavior.

### Gate 3: Privatize desktop transport

**Plan:** `docs/superpowers/plans/2026-08-24-private-desktop-transport.md`

- [ ] Require a per-launch token on every RPC.
- [ ] Put the internal server on an ephemeral loopback port behind Named Pipe.
- [ ] Reuse one frontend channel and enforce one WinUI process.

### Gate 4: Remove misleading and dead behavior

**Plan:** `docs/superpowers/plans/2026-08-24-truthful-ui-cleanup.md`

- [ ] Correct dashboard, GPU, and analytics output.
- [ ] Delete Windows Service/watcher and no-op RPCs.
- [ ] Remove pass-through frontend infrastructure and duplicate protobuf ownership.

### Gate 5: Make the repository reproducible

**Plan:** `docs/superpowers/plans/2026-08-24-reproducible-release.md`

- [ ] Declare and lock Python dependencies.
- [ ] Remove administrator-specific startup paths.
- [ ] Add the CPU-safe CI gate and run full local acceptance.

### Gate 6: Final comparison

- [ ] Run all backend and frontend tests and the `Release` `win-x64` build.
- [ ] Run `git diff --check`.
- [ ] Refresh GitNexus, then run `detect_changes(scope:"compare", base_ref:"aa3a29c")`.
- [ ] Confirm every changed flow is named by one of the five implementation plans.
- [ ] Update `docs/superpowers/acceptance/facevault-spec-checklist.md` with fresh command output.
