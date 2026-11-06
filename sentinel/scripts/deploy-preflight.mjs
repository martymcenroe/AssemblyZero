#!/usr/bin/env node
// Deploy preflight for pr-sentinel (#4698).
//
// pr-sentinel holds the Cerberus App key as a Worker secret, so whatever code
// is deployed decides what Cerberus approves. `npm run deploy` runs this file
// before `wrangler deploy`, and it refuses unless all three hold:
//
//   1. the checkout is on branch `main`;
//   2. HEAD is the commit `main` points to on origin right now, read with
//      `git ls-remote`, so a stale or locally rewritten origin/main ref does
//      not count;
//   3. sentinel/ has no uncommitted change: staged, unstaged or untracked.
//
// It is part of the `deploy` script itself rather than a `predeploy` hook,
// so `npm run deploy` cannot skip it. A check it could not make is a refusal,
// never a pass.
//
// Workers Builds deploys with `npx wrangler deploy` on its own checkout of
// main and does not run this file (docs/runbooks/0951).

import { execFileSync } from "node:child_process";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const SENTINEL_DIR = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const BRANCH = "main";

function git(args) {
  try {
    const out = execFileSync("git", args, {
      cwd: SENTINEL_DIR,
      encoding: "utf8",
      stdio: ["ignore", "pipe", "pipe"],
      env: { ...process.env, GIT_TERMINAL_PROMPT: "0" },
    });
    return { ok: true, out };
  } catch (err) {
    const detail = (err.stderr && String(err.stderr).trim()) || err.message;
    return { ok: false, out: detail };
  }
}

// `git status --porcelain=v1 -z`: each entry is "XY PATH", and a rename or
// copy carries its original path as the next NUL-separated field.
function changedEntries(statusOut) {
  const fields = statusOut.split("\0");
  const entries = [];
  for (let i = 0; i < fields.length; i++) {
    const field = fields[i];
    if (!field) continue;
    entries.push(field);
    const x = field[0];
    if (x === "R" || x === "C") i++;
  }
  return entries;
}

function deployRefusals() {
  const refusals = [];

  const branch = git(["symbolic-ref", "--quiet", "--short", "HEAD"]);
  const head = git(["rev-parse", "HEAD"]);
  const headSha = head.ok ? head.out.trim() : null;
  if (!head.ok) {
    refusals.push(`could not read HEAD: ${head.out}`);
  }
  if (!branch.ok) {
    refusals.push(`HEAD is detached at ${headSha ?? "an unknown commit"}, not on branch ${BRANCH}.`);
  } else if (branch.out.trim() !== BRANCH) {
    refusals.push(`the checkout is on branch ${branch.out.trim()}, not ${BRANCH}.`);
  }

  const remote = git(["ls-remote", "--exit-code", "origin", `refs/heads/${BRANCH}`]);
  if (!remote.ok) {
    refusals.push(`could not read ${BRANCH} from origin, so the commit cannot be checked: ${remote.out}`);
  } else {
    const [originSha, ref] = remote.out.trim().split("\n")[0].split("\t");
    if (ref !== `refs/heads/${BRANCH}` || !originSha) {
      refusals.push(`origin answered for ${BRANCH} with an unreadable line: ${remote.out.trim()}`);
    } else if (headSha && headSha !== originSha) {
      refusals.push(`HEAD is ${headSha}, but ${BRANCH} on origin is ${originSha}.`);
    }
  }

  const status = git(["status", "--porcelain=v1", "-z", "--untracked-files=all", "--", "."]);
  if (!status.ok) {
    refusals.push(`could not read the state of sentinel/: ${status.out}`);
  } else {
    const entries = changedEntries(status.out);
    if (entries.length) {
      refusals.push(
        `sentinel/ has ${entries.length} uncommitted change(s):\n` +
          entries.map((entry) => `    ${entry}`).join("\n"),
      );
    }
  }

  return { refusals, headSha };
}

function main() {
  const { refusals, headSha } = deployRefusals();
  if (refusals.length) {
    process.stderr.write(
      "pr-sentinel deploy refused: it deploys only from a clean main equal to main on origin (#4698).\n" +
        refusals.map((reason) => `  - ${reason}`).join("\n") +
        "\n",
    );
    process.exit(1);
  }
  process.stdout.write(`pr-sentinel deploy preflight passed: clean ${BRANCH} at ${headSha}, equal to ${BRANCH} on origin.\n`);
}

// Always runs: a guard on how the file was invoked could fail open.
main();
