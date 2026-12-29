"""Local operator interface and foreground queue consumer. Never served over MCP."""

from __future__ import annotations

import json
import time
from pathlib import Path

from nexus_packs.errors import NexusError

from . import handoff, policy
from .reduction import validate_program
from .worker_process import run_worker


def arguments(parser):
    commands = parser.add_subparsers(dest="operation", required=True)
    example = commands.add_parser("example", help="Write a new reviewable example directory")
    example.add_argument("directory", type=Path)
    example.add_argument(
        "--family",
        action="store_true",
        help="Match a family of script labels with one trusted reference",
    )
    for command, help_text in (
        ("enable", "Pin a trusted worker and opt a profile into future handoffs"),
        ("disable", "Withdraw the binding and hide every derived tool"),
        ("run", "Run the pinned operator worker until stopped or disabled"),
        ("status", "Show the last 100 jobs and their measurements"),
        ("inspect", "Inspect a job, result and proposed tool"),
        ("promote", "Activate a tested candidate in its original profile"),
        ("retire", "Withdraw a derived tool or cancel a job"),
        ("retry", "Retry a failed or deferred handoff after checking the previous outcome"),
    ):
        child = commands.add_parser(command, help=help_text, description=help_text)
        child.add_argument("profile")
        if command in ("inspect", "promote", "retire", "retry"):
            child.add_argument("job")
        if command in ("enable", "run", "promote"):
            child.add_argument("--config", type=Path, required=True)
        if command == "enable":
            child.add_argument(
                "--trust",
                action="store_true",
                help="I reviewed the worker, reference commands and data policy",
            )
            child.add_argument(
                "--allow-auto",
                action="store_true",
                help="Authorise tested local calculations for rules marked auto",
            )
        if command == "run":
            child.add_argument(
                "--once", action="store_true", help="Drain up to 100 queued jobs and exit"
            )
        if command == "retry":
            child.add_argument(
                "--reconciled",
                action="store_true",
                help="I checked the previous attempt and authorise a retry",
            )


def _match(view, config):
    if not view.worker or view.worker["policy"] != config.fingerprint:
        raise NexusError(
            "No matching worker approval. Check the policy and executable versions before enabling."
        )


def _reply(result, job):
    # Worker output is untrusted data. There are no command, description, path,
    # permission, provider, source-code or installation fields in this protocol.
    if (
        type(result) is not dict
        or type(result.get("format")) is not int
        or result["format"] != 1
        or result.get("job") != job
    ):
        raise NexusError("Wrong worker receipt.")
    keys = {"job", "format", "outcome"}
    if result.keys() == keys and result["outcome"] == "defer":
        return None
    if result.keys() != keys | {"program"} or result["outcome"] != "candidate":
        raise NexusError("Invalid worker response.")
    validate_program(result["program"])
    return result["program"]


def _one(gateway, config, row, token):
    profile = gateway.profile
    job = row["job"]
    key = handoff.route(config.rules, row["source"], row["label"], row["revision"])
    rule = config.rules.get(key)
    outcome = {}
    stage = "configuration_changed"

    def check():
        view = gateway.store.view(profile)
        _match(view, config)
        if not handoff.claimed(gateway.learner, profile, view, job, token):
            raise NexusError("The observation is stale.")
        return view

    try:
        view = check()
        _match(view, policy.load(config.path))
        signal = handoff.signal(row)
        if rule:
            stage = "reference_failed"
            rule = policy.training(
                rule,
                row["label"],
                config.references.get(key),
                config.document["timeout"],
                check=check,
            )
            signal["description"] = rule["description"]
        check()
        stage = "worker_failed"
        result = run_worker(
            config.document["command"],
            config.pin,
            {
                "format": 1,
                "job": job,
                "signal": signal,
                "examples": rule["examples"] if rule else [],
            },
            timeout=config.document["timeout"],
        )
        stage = "invalid_response"
        program = _reply(result, job)
        if program is None:
            outcome = {"state": "deferred"}
        elif not rule:
            # An unlisted issue may receive a draft. There are no operator tests
            # for it and no transition from this state directly to active.
            outcome = {"state": "proposed", "program": program}
        else:
            stage = "verification_failed"
            report = policy.benchmark(
                program,
                rule,
                config.references.get(key),
                config.document["timeout"],
                check=check,
                label=row["label"],
            )
            stage = "configuration_changed"
            _match(check(), policy.load(config.path))
            auto = rule["auto"] and view.worker["auto"] and view.mode == "auto" and report["faster"]
            outcome = {
                "state": "active" if auto else "candidate",
                "benchmark": report,
                "program": program,
                "description": rule["description"],
            }
    except Exception:  # noqa: BLE001 - A provider can raise errors containing private data.
        outcome = {"state": "failed", "problem": stage}
    state = handoff.finish(
        gateway.learner,
        profile,
        gateway.store.view(profile),
        job,
        token,
        **outcome,
    )
    return {"job": job, "state": state}


def consume(gateway, config, *, once):
    """One operator process per profile is sufficient. Concurrent consumers share claims."""
    view = gateway.store.view(gateway.profile)
    _match(view, config)
    epoch = view.worker["epoch"]
    jobs = []
    if not once:
        print(json.dumps({"state": "listening", "profile": gateway.profile}), flush=True)
    while True:
        view = gateway.store.view(gateway.profile)
        if not view.worker or view.worker["epoch"] != epoch:
            break
        task = handoff.claim(gateway.learner, gateway.profile, view)
        if not task:
            if once:
                break
            time.sleep(0.5)
            continue
        result = _one(gateway, config, *task)
        if once:
            jobs.append(result)
            if len(jobs) >= 100:
                break
        else:
            print(json.dumps(result), flush=True)
    return {"processed": len(jobs), "jobs": jobs} if once else {"state": "stopped"}


def command(store, args):
    from nexus_packs.gateway import Gateway

    action = args.operation
    if action == "example":
        return policy.example(args.directory, family=args.family)
    profile = args.profile
    view = store.view(profile)
    gateway = Gateway(store, profile)
    if action == "enable":
        if not args.trust:
            raise NexusError(
                "Review the worker, script files, synthetic data and references, then pass --trust."
            )
        config = policy.load(args.config)
        settings = config.settings(args.allow_auto)
        store.bind_worker(profile, settings)
        return {
            "enabled": True,
            "profile": profile,
            "auto": args.allow_auto,
            "policy": config.fingerprint,
        }
    if action == "disable":
        store.bind_worker(profile, None)
        return {"enabled": False, "profile": profile}
    if action == "status":
        if not view.worker and not (store.home / "outcomes.sqlite3").is_file():
            return {"enabled": False, "auto": False, "jobs": []}
        return handoff.inspect(gateway.learner, profile, view)
    if action == "inspect":
        return handoff.inspect(gateway.learner, profile, view, args.job)
    if action == "run":
        return consume(gateway, policy.load(args.config), once=args.once)
    if action == "promote":
        _match(view, policy.load(args.config))
    return handoff.transition(
        gateway.learner,
        profile,
        view,
        args.job,
        action,
        reconciled=getattr(args, "reconciled", False),
    )
