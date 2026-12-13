# Proof & Pace · Firestore Security Specification (Phase 0 TDD)

## 1. Data Invariants
1. **Default Deny**: Any path not explicitly matched (`/users/{userId}`, `/work_items/{workItemId}`, `/decision_runs/{runId}`, `/chat_notes/{noteId}`) is denied for all reads and writes.
2. **Verified Identity Gate**: Every read and write requires an authenticated user with `request.auth.token.email_verified == true`.
3. **Strict PII Isolation**: `/users/{userId}` contains email PII; `get`, `create`, and `update` are restricted exclusively to `request.auth.uid == userId`. `list` and `delete` on `/users` are denied.
4. **Owner-Bound Collections & Query Enforcement**: Every `get`, `list`, `create`, `update`, and `delete` on `/work_items`, `/decision_runs`, and `/chat_notes` enforces `ownerId == request.auth.uid` on both rules and queries.
5. **Immutable Identity & Server Timestamps**: `uid`, `ownerId`, and `createdAt` can never change after creation; `createdAt` and `updatedAt` MUST equal `request.time`.
6. **Terminal State Locking**: Once a `work_items` document reaches `status == 'completed'`, no further updates are permitted.
7. **Strict Schema & Size Caps**: All document IDs match `^[a-zA-Z0-9_\-]+$` (`<= 128` chars), every string enforces exact `minLength`/`maxLength` from `firebase-blueprint.json`, and shadow/unknown keys are rejected via `hasAll`/`hasOnly` on create and `affectedKeys().hasOnly(...)` on update.

## 2. The "Dirty Dozen" Adversarial Payloads (All Must Be Rejected)

1. **Shadow Field Injection (UserProfile Create)**: `{ uid, displayName, email, createdAt, updatedAt, isAdmin: true }` -> Rejected by `keys().hasOnly(...)`.
2. **Identity Spoofing (WorkItem Create)**: Authenticated as `uid_alice`, sending `{ ownerId: "uid_bob", ... }` -> Rejected by `data.ownerId == request.auth.uid`.
3. **Unverified Email Bypass**: Authenticated with `email_verified: false` attempting any write -> Rejected by `isVerifiedUser()`.
4. **Client Timestamp Forgery**: Creating a `WorkItem` with client-chosen `createdAt` instead of `request.time` -> Rejected by `incoming().createdAt == request.time`.
5. **Cross-User PII Read**: `uid_alice` reading `/users/uid_bob` -> Rejected by `isOwner(userId)`.
6. **Blanket User List Scraping**: Listing `/users` -> Rejected (`allow list: if false`).
7. **ID Poisoning**: Creating `/work_items/<200-char-or-special-char-id>` -> Rejected by `isValidId(workItemId)`.
8. **Denial-of-Wallet Oversized String**: Creating a `WorkItem` with `title` of 500 chars (`> 140`) or `goal` of 10,000 chars (`> 5000`) -> Rejected by `isValidWorkItem`.
9. **Owner Takeover on Update**: Updating a `WorkItem` to change `ownerId` or `createdAt` -> Rejected by immutability and `affectedKeys().hasOnly(...)`.
10. **Terminal State Mutation**: Updating a `WorkItem` whose `existing().status == 'completed'` -> Rejected by `existing().status != 'completed'`.
11. **Value Poisoning on Update**: Updating allowed key `status` on `WorkItem` to an invalid enum `"hacked"` -> Rejected by `isValidWorkItem(incoming())` running first in `allow update`.
12. **Out-of-Bounds Numeric Payload**: Creating a `DecisionRun` with `questionCount: 999` (`> 20`) or `questionCount: 0` (`< 1`) -> Rejected by `isValidDecisionRun`.
