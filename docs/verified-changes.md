# Collected API changes (Stripe and OpenAI): links to check by hand

Collected 21 Dec 2026 from the official docs. **Spot-check every link yourself before you rely on it.** My reader of those pages was automated and the Stripe changelog page was only partly read (the first ~100k of ~256k characters), so older changes may be missing. Entries marked "detail page read: no" come from the changelog or deprecations list only, so the exact code impact is unconfirmed.

## Review status (after a second reader checked, 21 Dec 2026)

| Entry | Status |
|---|---|
| S1 | Confirmed by two readers against the official page. |
| S2 | Read by the first reader and checked by hand by Yosef (21 Dec 2026). Confirmed. The second reader couldn't open the page, but that was its browser, not the page. |
| S3 | Second reader opened it, but its impact text mentions a different API version. Likely related to a similar 2026-08-26 (Dahlia) entry in the Stripe changelog. **Resolve this by hand.** |
| S4 | Not confirmed by either reader. Treat as unverified. |
| O1-O5 | Confirmed against OpenAI's deprecations page. |

"Confirmed" means a reader opened the page. It does not mean a human has checked it. Do that for anything you publish.

---

## Stripe

### S1. `payment_method_types` removed from Checkout Sessions
- API version: 2026-09-30.endive (breaking)
- What changed: passing `payment_method_types` when creating a Checkout Session now returns a **400 error**. Use dynamic payment methods, or the new `allowed_payment_method_types` parameter (it silently filters incompatible methods instead of erroring).
- Source: https://docs.stripe.com/changelog/endive/2026-09-30/remove-payment-method-types-checkout-sessions
- Detail page read: yes
- Python before:
  ```python
  stripe.checkout.Session.create(payment_method_types=["card"], mode="payment", ...)
  ```
- Python after (keep the restriction):
  ```python
  stripe.checkout.Session.create(allowed_payment_method_types=["card"], mode="payment", ...)
  ```
  or just delete the parameter to use dynamic payment methods from the Dashboard.
- Notes for the fixer: two valid fixes with different meaning. Deleting the parameter changes behaviour. Medium confidence at best, and the PR should explain the choice.

### S2. `billing_cycle_anchor` becomes an object
- API version: 2026-09-30.endive (breaking)
- What changed: when updating or resuming a Subscription, `billing_cycle_anchor` must be an object with a `type` field instead of a string. On preview invoices, `subscription_details.billing_cycle_anchor` needs `type` and `timestamp`.
- Mapping: `"now"` becomes `{type: "now"}`, `"unchanged"` becomes `{type: "unchanged"}`, a timestamp becomes `{type: "timestamp", timestamp: 1234567890}` (preview invoices).
- Source: https://docs.stripe.com/changelog/endive/2026-09-30/polymorphic-billing-cycle-anchor
- Detail page read: yes
- Python before:
  ```python
  stripe.Subscription.modify(sub_id, billing_cycle_anchor="now")
  ```
- Python after:
  ```python
  stripe.Subscription.modify(sub_id, billing_cycle_anchor={"type": "now"})
  ```
- Notes for the fixer: a clean, mostly deterministic rewrite. Good "high confidence" example. Beware values that come from variables, which can't be rewritten safely.

### S3. `payment_method_types` removed from PaymentIntents and SetupIntents
- API version: 2026-09-30.endive (breaking)
- Source: https://docs.stripe.com/changelog/endive/2026-09-30/removes-the-payment-method-types-parameter-from-payment-intents-and-setup-intents
- Detail page read: no (title and "breaking" label only)
- Open question: the second reader says this page's impact text mentions a different API version. The changelog also lists a near-identical 2026-08-26 (Dahlia) entry, so these may be two related changes. Don't build a record from this until it's sorted out.

### S4. Payment request button deprecated in Elements
- API version: 2026-09-30.endive (labelled breaking in the list)
- Source: https://docs.stripe.com/changelog/endive/2026-09-30/deprecate-payment-request-button
- Detail page read: no

---

## OpenAI (retirements and renames)

Source for all of these: https://developers.openai.com/api/docs/deprecations (read: yes, first ~100k of ~115k characters)

### O1. GPT-4o and GPT-4.1 families retired
- Notice: 14 Oct 2026. **Shutdown: 14 Jan 2027.**
- Retired: `gpt-4o`, `gpt-4o-mini`, `gpt-4.1`, `gpt-4.1-mini` and their dated snapshots.
- Recommended replacement: `gpt-6-luna`
- Code impact: the `model="..."` string.
- Notes for the fixer: a rename is easy to do but not guaranteed to behave the same (prompts, cost, output format). Medium confidence, and the PR should say "test your prompts".

### O2. Text-to-speech models retired (a trap for naive find-and-replace)
- Notice: 1 Oct 2026. Shutdown: 6 Jan 2027.
- Retired: `tts-1`, `tts-1-hd`, `gpt-4o-mini-tts` and snapshots.
- Replacement: `gpt-realtime-2.1-mini`, **which the page says is not usable on `/v1/audio/speech`**. You'd have to move to the Realtime API.
- Notes for the fixer: this is the ideal "no safe fix" case. A search-and-replace would produce broken code, so the PR should explain the migration instead of rewriting.

### O3. Transcription models and the translations endpoint
- Notice: 26 Aug 2026. Shutdown: 26 Feb 2027.
- Retired: `whisper-1`, `gpt-4o-transcribe`, `gpt-4o-mini-transcribe`, `gpt-4o-transcribe-diarize` (replacements: `gpt-live-transcribe` or `gpt-transcribe`), and the endpoint `/v1/audio/translations` (replacement: `/v1/realtime/translations`).

### O4. Older GPT-5 models
- Notice: 1 Oct 2026. Shutdown: 1 Apr 2027.
- Retired: `gpt-5.1`, `gpt-5.3-codex`, `gpt-5.4-nano` (replacements: `gpt-6.2-sol` or `gpt-6-luna`).

### O5. EU data residency and `service_tier`
- Notice: 18 Nov 2026. Shutdown: 11 Jan 2027.
- What changed: GPT-5.2, GPT-5.4 and GPT-5.4 mini with EU data residency and `service_tier` of `fast` or `priority` are being retired. Replacement: same models with `service_tier: default`, or the GPT-6.2 family.
- Code impact: a parameter value, not a model name. Good example of a change that isn't a rename.

---

## Why these are good test cases

- **Candidate for a high-confidence fix (S2 is now confirmed):** S2, and only for literal values like `"now"` or `"unchanged"` on subscription updates and resumes. Skip variables. A timestamp is the preview-invoice case only.
- **Medium confidence at most:** O1 and O5. A rename or new parameter value looks mechanical, but nothing guarantees the same behaviour (output quality, cost, data residency).
- **Judgement calls (the PR must explain):** S1.
- **Should refuse to auto-fix:** O2, since the replacement isn't a drop-in.
- **Real deadline:** O1 lands on 14 Jan 2027, a few weeks away. That's your launch hook, and it matters most for anyone still running `gpt-4o` or `gpt-4.1`.
