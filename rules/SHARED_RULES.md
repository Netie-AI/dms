# Netie shared rules

Founder 2026-12-27: the same mistakes keep coming back across Netie repos. Every repo follows these rules, and CI checks the ones a machine can check.

1. A bug that comes back is fixed once at its cause, and the fix leaves a test or lint rule that fails if the cause returns.
2. Every BUGS.md line uses the format in that file. A fixed line names the test or lint rule that guards it, and that test must exist.
3. An answer, figure or status shown to a person has one source of truth. Two labels on the same result never contradict each other.
4. A failure is shown as a failure. It is never shown as an empty list, a zero, or a success.
5. Model calls keep what the provider needs to continue a conversation, including tool-call signatures, and a busy provider is retried or queued within a limit.
6. Tests do not depend on wall-clock speed of the CI machine.
7. No hand-written word lists decide what a question means. The model reads the question and code checks the result.
8. Never weaken a gate, skip a test or loosen an assertion to get green.
9. These repos are public. No secrets, keys, customer data, private hosts or held-out evaluation content.
