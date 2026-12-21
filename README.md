# Diffscope

Map the footprint of a Git diff and save an offline review checklist.

![CI](https://img.shields.io/github/actions/workflow/status/mohesh1502/diffscope/verify.yml?branch=main) ![License](https://img.shields.io/github/license/mohesh1502/diffscope) ![Release](https://img.shields.io/github/v/release/mohesh1502/diffscope)

![Diffscope offline report using synthetic data](preview.png)

## Quickstart

Use Python 3.10+ with no pip packages. Repository mode also needs a local Git that supports `--no-lazy-fetch`. The synthetic demo works without Git.

```sh
python3 diffscope.py --demo --html demo.html
```

Open `demo.html` locally. The six-file billing example contains 203 insertions and 44 deletions. The largest file accounts for 45% of the edited lines. Choose **Check tests**, mark one file as reviewed, then choose **Unreviewed**. Save the whole checklist, including the files hidden by filters, before closing the report.

## Review your own change

```sh
python3 diffscope.py --repo ../app
python3 diffscope.py --repo ../app --staged --html staged.html
python3 diffscope.py --repo ../app --base main --redact --json
```

| Mode | Comparison |
|---|---|
| Default | Tracked working tree against index |
| `--staged` | Index against HEAD, including a first commit |
| `--base REV` | Current tracked working tree against a local commit |
| `--demo` | Built-in fixture with a rename and a binary file |

Untracked files are excluded. Git identifies renames, and the search box matches the old and new paths. Binary entries appear separately since they lack line counts. The footprint chart uses the width of each file for its share of changed lines. Green represents additions and coral represents removals. The table gives exact numbers.

The test hint compares changed code and test file stems, such as `receipt.ts` and `receipt.test.ts`, or `Invoice.java` and `InvoiceTest.java`. Binary entries cannot satisfy a test match. Names can coincide across folders, and unrelated test names may cover the code. Inspect the tests before drawing conclusions about coverage. A checked circle records your review choice in this tab until reload.

## Privacy and limits

- The report contains path names, counts and labels. Source patches, remote URLs, authors and commit messages are excluded. Use `--redact` to replace both old and new paths before sharing. File sizes and test hints remain visible.
- The HTML has a restrictive hash-based content security policy and embeds its own scripts and styles. No network access or browser storage is needed. File names are inserted as plain text. Each report requires a fresh output path and starts with owner-only permissions on Unix.
- Run only in trusted local repositories. Git can invoke filters configured for your working tree. External diff helpers, text conversions, filesystem monitors and lazy object downloads are disabled. Diffscope does not fetch missing objects.
- Reports stop at 5,000 files or 4 MiB of Git metadata. Each Git command reads at most 4 MiB plus one overflow byte from stdout and times out after 30 seconds. Exit status 0 indicates a valid snapshot including an empty one. Exit status 2 signals an invalid option, a failed comparison or an output error.

## Verification

```sh
python3 -B -m unittest -v
python3 browser_check.py
```

The second command is an optional development check using Playwright with Chromium installed. Set `CHROME_BIN` to an existing Chrome executable if needed. It runs offline with a temporary browser context at 360 and 1280 pixels. It exercises checklist export, filtering, sorting, empty and hostile file-name fixtures, and checks for network activity and browser errors.

Released under the [MIT license](LICENSE).
