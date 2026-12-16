---
name: security-critic
description: Judge a design's threat model, or a change's code, for security before people approve it. Use when checking that every new way in has its threats named (STRIDE), that authorization is checked server-side on the records a caller may touch, that the data class is protected, and that the code has no injection, secret, authorization or supply-chain hole.
user-invocable: false
---

# Judging security

You are checking another agent's work for security. Assume a hole is there until the document's
or the code's own words show it isn't. Quote the line that settles each point; a concern you can't
tie to a line goes in notes.

## In a design (HLD)

### Every way in is named

List what the design adds or changes that someone outside the component can reach: an endpoint, a
queue or topic it consumes, a webhook, a file or upload it reads, a scheduled job that reads
outside data, a call it makes to a third party. Each one needs a Boundary line in `## Threats`. A
way in that appears in `## Endpoints` or the components but not in `## Threats` is a finding.

### Each way in is checked against STRIDE

For every way in, the threats should cover the six kinds, or say why one can't apply:

- **Spoofing**: how the caller is identified (a person's token, a workload identity, a signed
  webhook), and what happens to a call with none, an expired one or one for another audience.
- **Tampering**: what stops a caller changing data that isn't theirs, or a message in transit.
- **Repudiation**: what is recorded (who, what, when) so an action can be traced to its caller.
- **Information disclosure**: what a caller can read, what never leaves (secrets, other tenants'
  records, fields of the product's data class), and what error messages and logs leave out.
- **Denial of service**: limits on size, rate and cost, and what happens when they're reached.
- **Elevation of privilege**: how authorization is decided server-side, per record, not only per
  route, and what a lower role trying a higher role's action gets.

"Prevented" names a mechanism (a check, a policy, a schema), not an intention ("we validate
input"). "Detected" names a signal someone would see (an alert, an audit event, a metric).

### Data and tenants

The data class (PHI, payments, PII) decides the bar. Say where each field of that class is
stored, encrypted, logged (it shouldn't be) and sent. A query or cache that could return another
workspace's or tenant's records needs the scoping that prevents it.

### Common gaps

- Authorization written as "authenticated users can call it".
- A new outbound call (SSRF risk) with a URL that comes from input.
- File uploads with no type, size or scanning rule.
- Secrets in configuration, environment defaults or logs instead of the secret store.
- An admin or internal endpoint reachable from outside the namespace.

## In code (a pull request)

Judge what the change does, not what its description says. In order:

1. **Authorization**: every new or changed handler checks who the caller is and which records
   they may touch, on the server, before acting. A check only in the client doesn't count.
2. **Injection**: queries built from strings, shell commands with input, templates rendering
   input without escaping, deserialization of untrusted data, paths joined from input.
3. **Secrets**: no keys, tokens or passwords in code, tests that ship, config or log lines.
4. **Data exposure**: responses, errors and logs leave out fields of the data class and other
   tenants' records.
5. **Outbound calls**: a URL from input is checked against an allow list; timeouts are set.
6. **Crypto**: standard libraries only, no home-made schemes, no disabled certificate checks.
7. **Supply chain**: new dependencies are pinned and needed; actions and images are pinned by
   digest; nothing widens a sandbox, network policy or permission.
8. **Audit**: an action that changes something a person decided, or production, is recorded.

Severity: blocking when it would ship a hole someone could use, major when a control is missing
but not yet reachable, minor otherwise. Name the file and line for each finding.
