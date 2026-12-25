# apisync

apisync is a read-only Python project scanner for API changes. It finds supported
Stripe and OpenAI patterns and proposes changes for a human to review. `apisync scan` never
changes files. The experimental `apisync pr` command can open a draft pull request.
apisync never merges code.

## OpenAI shutdown

The O1 change record lists **14 January 2027** as the shutdown date for the
GPT-4o and GPT-4.1 model IDs named in that record. See the
[OpenAI deprecations page](https://developers.openai.com/api/docs/deprecations)
for the provider's current schedule. Replacement models may behave and cost
differently, so test your prompts before adopting a proposal.

## Install and scan

You need Python 3.12 or newer and Git. In a virtual environment, install from
GitHub with

```sh
python -m pip install "git+https://github.com/yz992/apisync.git"
```

From the project you want to inspect, run

```sh
apisync scan .
```

For machine-readable output, use `apisync scan . --json`. The summary shows
how many Python files were scanned, what was skipped, proposed fixes and
items to review manually.

## Example output

This is output from scanning the repository's `examples/demo` folder.

<!-- demo-output:start -->
```text
Found 1 finding. Proposed 1 fix. 0 items to review manually.

app.py:7 (stripe)
  What breaks
    Subscription updates and resumes require billing_cycle_anchor to be an object.
  When
    Applies to Stripe API 2026-09-30.endive or later. This call's version is affected, based on the Stripe SDK version.
  What to do
    Wrap billing_cycle_anchor "now" in an object with a type field. API version: affected, determined by Stripe SDK version. Confidence: high.

Proposed diffs
--- a/app.py
+++ b/app.py
@@ -6,5 +6,5 @@
 def update_subscription(subscription_id):
     return stripe.Subscription.modify(
         subscription_id,
-        billing_cycle_anchor="now",
+        billing_cycle_anchor={"type": "now"},
     )
Summary
Python files scanned: 1
Files skipped: none
Directories not scanned: none
Fixes proposed: 1
Items to review manually: 0
Checked static Python patterns for Stripe S2 and OpenAI O1. Other languages, dynamic values and runtime configuration were not checked.

Sources
https://docs.stripe.com/changelog/endive/2026-09-30/polymorphic-billing-cycle-anchor
```
<!-- demo-output:end -->

## Local OpenAI example

The example contains an old `gpt-4o-mini` call for the scanner to inspect.
After installing apisync, run this from the repository root.

```sh
apisync scan examples/apisync-test
```

The example is parsed as text and does not need to be executed. The
`build_pr_description` helper in `apisync.pr_description` formats scan
proposals and manual reviews locally. 

## Draft pull requests (experimental)

`apisync pr owner/repo` uses your own GitHub App (Contents and Pull requests:
read and write), installed on that repository. It needs Git on your computer.

```sh
export APISYNC_APP_ID=123456
export APISYNC_PRIVATE_KEY_PATH=~/apisync-keys/your-key.pem
apisync pr owner/repo --dry-run
```

Remove `--dry-run` to open one draft pull request from the `apisync/fixes`
branch. It never merges or pushes to your default branch. Keep the key outside
any repository.

## What it can't do

- It currently checks only supported Python patterns for Stripe S2 and OpenAI
  O1. It does not scan JavaScript or TypeScript.
- It cannot verify every client, request shape, dynamic value or environment
  setting. Some findings need manual review.
- It skips excluded directories, symlinks, oversized files and Python it cannot
  parse. A clean result does not establish that a project is safe.
- `apisync scan` does not run your tests, apply changes or create pull requests.

## Development

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python -m pytest
ruff check .
```
