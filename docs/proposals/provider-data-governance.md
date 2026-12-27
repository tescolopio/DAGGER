# Proposal: per-project data-sharing controls

Status: proposed, not implemented (2026-12-26).

## Problem

Trusting a provider for a project currently answers only "may this provider be called?". It does not answer
"what may be sent to it?" or "what was sent?". Repository discovery reads documents from the working tree,
including files git does not track, and sends them to the selected provider.

## What exists today

- `ProjectProviderPolicy` (`src/dagger/dynamic/models.py`): `allowed_providers`, `blocked_providers`,
  `execution_trust_confirmed`, `allowed_cost_tiers`, paid-use authorization and `data_classification_max`.
- Project AI in the `PERSONAL_LOCAL` profile refuses to run without explicit provider trust.
- `data_classification_max` is compared with the classification of each request. Requests are labelled
  `internal` by default and nothing classifies the documents themselves, so it cannot separate a public
  README from a private note.
- Discovery (`ProjectDiscovery.inspect_existing_repo`) skips symlinks and hidden files, redacts recognised
  secrets, and is bounded to 20 documents, 30 KB each and 150 KB in total.

## Gaps

1. No project setting to include or exclude untracked or git-ignored files.
2. No project-defined exclusion patterns.
3. No per-document classification.
4. No separate consent for sharing documentation and source code.
5. Trust is the same for every provider; there is no per-provider limit on what it may receive.
6. No record of which files were sent, to which provider, in which call.

## Proposed changes, in order

1. **Transmission record.** For each project AI call, store the execution ID, provider, model, time and the
   path, size and SHA-256 of every repository file included. Store hashes, not contents. Show it in the CLI
   and GUI. This changes no behaviour and makes the other controls checkable.
2. **Safe file selection.** Send only git-tracked files by default. Add `include_untracked` (default off) and
   `exclude` glob patterns to the project policy. Keep hidden files excluded. In a directory without git,
   say so and require confirmation.
3. **Preview before the first send.** List the files and providers, and require confirmation when the set
   gains a file.
4. **Classification.** Let the policy map path patterns to `public`, `internal` or `confidential`. Label each
   request with the highest classification it contains, so the existing `data_classification_max` check
   becomes meaningful.
5. **Per-provider permissions.** Allow a lower maximum classification, and documentation-only access, for a
   named provider. Apply it to fallback and reviewer assignment as well.

## Limit to state plainly

Steps 2 to 5 govern what DAGGER puts into a prompt. A provider CLI that runs a task inside the workspace may
be able to read other files itself. Exclusions must not be presented as a guarantee for task execution unless
the worker is also confined, for example to a filtered copy of the repository. Confirming what each provider
CLI can read is part of this work.

## Done when

- A test shows an untracked file and an excluded file never appear in a prompt, including on retry, fallback
  and semantic review.
- Every provider call that includes repository files has a matching transmission record.
- A provider without permission for a classification is never assigned a request that contains it.

## Open questions

- Should existing projects switch to tracked-files-only automatically, or be asked?
- How long should transmission records be kept?
