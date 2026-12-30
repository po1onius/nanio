# Rattle proof example attribution

[Word.antt](../../proofs/Word.antt) and its [specification](../../specs/Word.antt) adapt `tests/programs/by_hand/atomic` from the pinned Rattle release. They preserve the structure of the atomic ownership and single-step call proofs, use the target's `usize` type, constrain nanio's task control word and prove reads, resets, completion and compare-and-exchange separately.

Copyright 2026 Anthropic PBC

The example is available under the [Apache License 2.0](Rattle-Apache-2.0.txt). The verified Rattle source tree includes the original files and accompanying `NOTICE`.
