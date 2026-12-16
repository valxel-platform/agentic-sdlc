# The committed eval corpus

Cases the tools staging plane replays at every release that changes what steers the models
(valxel_sdlc.release_evals). They are fictional sample products (the `acme-*` examples): no customer
data, reviewed like code, and runnable on a new install with no history. Production's own cases are
replayed separately, inside production's boundary, by the release rehearsal.

Each line of a `*.jsonl` file is one eval case (valxel_sdlc.eval_case.EvalCase). A case with no
`label` and no `output` is scored on whether the new draft passes its checks and its critic, and on
the share of must-haves met. Add `output` (the document people approved) and a `label`
(`{"decision": "approve"}` or `{"decision": "revise", "reason": "..."}`) to also score whether the
critic agrees with people.

To add a case from real work: `valxel eval export --product <ID> --phase <PHASE> --out case.jsonl`,
take one line, replace everything that names the customer, their people or their data with the
sample product's, and open a pull request. Never commit a case you haven't rewritten this way.

A change here is a trigger (sdlc-config/config/evals.yaml): the next release replays the corpus.

Feature cases (`features.jsonl`, ADR 0018) aren't replayed: the release job's own throwaway eval
install drives them through the candidate's API from intake (phase `discovery`, a `description` in
`ctx`), or from a later phase with the approved documents before it in `ctx.parent_texts`, three
trials each, deciding gates as `label` says. Inception cases are still replayed.
