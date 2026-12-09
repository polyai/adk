"""Deployments command family: manage deployments and experiments.

Copyright PolyAI Limited
"""

import logging
import sys
from argparse import (
    ArgumentParser,
    Namespace,
    RawTextHelpFormatter,
    _SubParsersAction,
)
from typing import TYPE_CHECKING, Any, Optional

from poly.cli_commands.base import BUILDER_API_GROUP, BaseCommand, Parents
from poly.cli_commands.shared import (
    branch_id_map,
    fail,
    fetch_branch_id_map,
    load_project,
    resolve_branch_id,
)
from poly.output.json_output import json_print

if TYPE_CHECKING:
    from poly.project import AgentStudioProject

logger = logging.getLogger(__name__)


class DeploymentsCommand(BaseCommand):
    """Manage deployments and experiments for the project."""

    command = "deployments"

    group = BUILDER_API_GROUP

    @classmethod
    def add_arguments(cls, subparsers: _SubParsersAction[ArgumentParser], parents: Parents) -> None:
        """Register the ``deployments`` subcommand tree."""
        deployments_parser = subparsers.add_parser(
            "deployments",
            parents=[parents.verbose],
            help="Manage deployments for the project.",
            description=(
                "Manage deployments for the project.\n\nExamples:\n  poly deployments list\n"
            ),
            formatter_class=RawTextHelpFormatter,
        )

        deployments_subparsers = deployments_parser.add_subparsers(
            dest="deployments_subcommand", required=True
        )

        deployment_list_parser = deployments_subparsers.add_parser(
            "list",
            parents=[parents.path, parents.json, parents.verbose],
            help="List deployments for the project.",
            description=(
                "List deployments for the project.\n\n"
                "Examples:\n"
                "  poly deployments list\n"
                "  poly deployments list --env live\n"
                "  poly deployments list --details\n"
            ),
            formatter_class=RawTextHelpFormatter,
        )
        deployment_list_parser.add_argument(
            "--env",
            "-e",
            type=str,
            default=None,
            choices=["sandbox", "pre-release", "live"],
            help=(
                "Environment to list deployments for. Defaults to live for projects using"
                " simplified deployments, otherwise sandbox."
            ),
        )
        deployment_list_parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help="Maximum number of versions to show. Shows all by default.",
        )
        deployment_list_parser.add_argument(
            "--offset",
            type=int,
            default=0,
            help="Number of versions to skip. Defaults to 0.",
        )
        deployment_list_parser.add_argument(
            "--hash",
            type=str,
            help="Hash of the version to start from.",
        )
        deployment_list_parser.add_argument(
            "--details",
            action="store_true",
            help="Output each deployment with detailed information.",
        )

        deployment_show_parser = deployments_subparsers.add_parser(
            "show",
            parents=[parents.path, parents.json],
            help="Show details for a specific deployment.",
            description=(
                "Show detailed metadata and included deployments for a specific"
                " version.\n\n"
                "Examples:\n"
                "  poly deployments show abc123def\n"
                "  poly deployments show abc123def --env live\n"
            ),
            formatter_class=RawTextHelpFormatter,
        )
        deployment_show_parser.add_argument(
            "hash",
            type=str,
            help="Version hash (or prefix) of the deployment to show.",
        )
        deployment_show_parser.add_argument(
            "--env",
            "-e",
            type=str,
            default=None,
            choices=["sandbox", "pre-release", "live"],
            help=(
                "Environment to query. Defaults to live for projects using simplified"
                " deployments, otherwise sandbox."
            ),
        )

        deployment_promote_parser = deployments_subparsers.add_parser(
            "promote",
            parents=[parents.path, parents.json, parents.verbose, parents.debug],
            help="Promote a deployment to the next environment.",
            description=(
                "Promote a deployment to the next environment.\n\nExamples:\n  poly deployments promote --from <deployment_id> --to <target_env>\n"
            ),
            formatter_class=RawTextHelpFormatter,
        )
        deployment_promote_parser.add_argument(
            "--from",
            dest="from_deployment",
            type=str,
            required=True,
            help="ID/env of the deployment to promote.",
        )
        deployment_promote_parser.add_argument(
            "--to",
            dest="to_env",
            type=str,
            required=True,
            choices=["pre-release", "live"],
            help="Target environment to promote to.",
        )
        deployment_promote_parser.add_argument(
            "--message",
            "-m",
            type=str,
            required=False,
            help="Optional message to include with the promotion (e.g. release notes or changelog). If not specified, current deployment message will be used instead",
        )
        deployment_promote_parser.add_argument(
            "--force",
            action="store_true",
            help="Force the promotion without confirmation. When used, the existing deployment message is kept unless --message is provided. This is default in non-interactive mode (e.g. when --json is used)",
        )
        deployment_promote_parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Show what would be promoted without actually promoting. Displays the deployment hash, target environment, and changes included.",
        )

        deployment_rollback_parser = deployments_subparsers.add_parser(
            "rollback",
            parents=[parents.path, parents.json, parents.verbose, parents.debug],
            help="Rollback main to a previous version.",
            description=(
                "Rollback a deployment to a previous version.\n\n"
                "Targets live for projects using simplified deployments, otherwise"
                " sandbox.\n\nExamples:\n  poly deployments rollback --to <deployment_id>\n"
            ),
            formatter_class=RawTextHelpFormatter,
        )
        deployment_rollback_parser.add_argument(
            "--to",
            dest="to_deployment",
            type=str,
            required=True,
            help="ID/env of the deployment to rollback to.",
        )
        deployment_rollback_parser.add_argument(
            "--message",
            "-m",
            type=str,
            required=False,
            help="Optional message to include with the rollback (e.g. release notes or changelog). If not specified, current deployment message will be used instead",
        )
        deployment_rollback_parser.add_argument(
            "--force",
            action="store_true",
            help="Force the rollback without confirmation. When used, the existing deployment message is kept unless --message is provided. This is default in non-interactive mode (e.g. when --json is used)",
        )
        deployment_rollback_parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Show what would be rolled back without actually rolling back. Displays the target deployment and reverted deployments.",
        )

        # EXPERIMENTS
        experiment_parser = deployments_subparsers.add_parser(
            "experiment",
            parents=[parents.verbose],
            help="Manage experiments for projects on simplified deployments.",
            description=(
                "Manage experiments for projects using the simplified deployment model.\n\n"
                "Experiments test a top-level branch against the current live version.\n"
                "Up to 8 experiments can run at once, each with a single variant.\n\n"
                "Examples:\n"
                "  poly deployments experiment start --name 'v2 test'"
                " --branch my-branch --traffic 50\n"
                "  poly deployments experiment list\n"
                "  poly deployments experiment active\n"
                "  poly deployments experiment update --traffic 30\n"
                "  poly deployments experiment end\n"
            ),
            formatter_class=RawTextHelpFormatter,
        )
        experiment_subparsers = experiment_parser.add_subparsers(
            dest="experiment_subcommand", required=True
        )

        experiment_start_parser = experiment_subparsers.add_parser(
            "start",
            parents=[parents.path, parents.json, parents.verbose],
            help="Start a new experiment.",
            description=(
                "Start a new experiment against the current live version.\n\n"
                "The variant must be a top-level branch. Traffic percentage (1-99)\n"
                "is the variant's share of the experiment's traffic. Live traffic is\n"
                "split evenly between running experiments, so with two running,\n"
                "--traffic 50 routes about 25% of live traffic to the variant.\n\n"
                "Examples:\n"
                "  poly deployments experiment start"
                " --name 'v2 test' --branch my-branch --traffic 50\n"
            ),
            formatter_class=RawTextHelpFormatter,
        )
        experiment_start_parser.add_argument(
            "--name",
            "-n",
            type=str,
            default=None,
            help="Name/label for the experiment. If omitted, prompts interactively.",
        )
        experiment_start_parser.add_argument(
            "--branch",
            type=str,
            default=None,
            help="Name of the top-level branch to test as the variant."
            " If omitted, prompts interactively.",
        )
        experiment_start_parser.add_argument(
            "--traffic",
            type=int,
            default=None,
            help="Percentage of the experiment's traffic to route to the variant (1-99)."
            " Defaults to 50 interactively.",
        )

        experiment_list_parser = experiment_subparsers.add_parser(
            "list",
            parents=[parents.path, parents.json, parents.verbose],
            help="List experiments for the project.",
            description=(
                "List experiments for the project.\n\n"
                "Examples:\n"
                "  poly deployments experiment list\n"
                "  poly deployments experiment list --limit 20\n"
            ),
            formatter_class=RawTextHelpFormatter,
        )
        experiment_list_parser.add_argument(
            "--limit",
            type=int,
            default=10,
            help="Number of experiments to show. Defaults to 10.",
        )
        experiment_list_parser.add_argument(
            "--offset",
            type=int,
            default=None,
            help="Number of experiments to skip before showing results.",
        )

        experiment_subparsers.add_parser(
            "active",
            parents=[parents.path, parents.json, parents.verbose],
            help="Show the currently running experiments.",
            description="Show the currently running experiments, if any.",
            formatter_class=RawTextHelpFormatter,
        )

        experiment_update_parser = experiment_subparsers.add_parser(
            "update",
            parents=[parents.path, parents.json, parents.verbose],
            help="Update the name and/or traffic split for an active experiment.",
            description=(
                "Update the name and/or traffic split for a running experiment.\n\n"
                "At least one of --name or --traffic must be given.\n\n"
                "Examples:\n"
                "  poly deployments experiment update --traffic 30\n"
                "  poly deployments experiment update --name 'v3 test'\n"
            ),
            formatter_class=RawTextHelpFormatter,
        )
        experiment_update_parser.add_argument(
            "--experiment",
            type=str,
            default=None,
            help="ID or name of the running experiment to update. Required with --json when"
            " more than one is running; otherwise prompts interactively.",
        )
        experiment_update_parser.add_argument(
            "--name",
            "-n",
            type=str,
            default=None,
            help="New name for the experiment.",
        )
        experiment_update_parser.add_argument(
            "--traffic",
            type=int,
            default=None,
            help="New percentage of the experiment's traffic to route to the variant (1-99).",
        )

        experiment_end_parser = experiment_subparsers.add_parser(
            "end",
            parents=[parents.path, parents.json, parents.verbose],
            help="End an active experiment and choose a winner.",
            description=(
                "End a running experiment and choose which branch wins.\n\n"
                "The winning branch is redeployed to live immediately and receives\n"
                "all live traffic. Asks for confirmation unless --force or --json\n"
                "is given.\n\n"
                "If --chosen-branch is omitted, an interactive prompt shows the\n"
                "control and variant branches for selection.\n\n"
                "Examples:\n"
                "  poly deployments experiment end"
                " --chosen-branch my-branch\n"
                "  poly deployments experiment end   # interactive\n"
            ),
            formatter_class=RawTextHelpFormatter,
        )
        experiment_end_parser.add_argument(
            "--experiment",
            type=str,
            default=None,
            help="ID or name of the running experiment to end. Required with --json when"
            " more than one is running; otherwise prompts interactively.",
        )
        experiment_end_parser.add_argument(
            "--chosen-branch",
            type=str,
            default=None,
            help="Name of the branch to keep as winner: the experiment's control or variant."
            " If omitted, prompts interactively.",
        )
        experiment_end_parser.add_argument(
            "--force",
            action="store_true",
            help="End the experiment and redeploy the winner to live without confirmation."
            " This is default in non-interactive mode (e.g. when --json is used)",
        )
        experiment_end_parser.add_argument(
            "--acknowledge-experiment",
            action="store_true",
            help="Allow the variant to win, which deploys to live, while other experiments"
            " are running.",
        )

    @classmethod
    def run(cls, args: Namespace) -> None:
        """Dispatch to the matching deployments sub-handler."""
        if args.deployments_subcommand == "list":
            cls.deployments_list(
                args.path,
                args.env,
                args.limit,
                args.offset,
                args.hash,
                args.json,
                args.details,
            )
        elif args.deployments_subcommand == "show":
            cls.deployments_show(
                args.path,
                args.hash,
                args.env,
                args.json,
            )
        elif args.deployments_subcommand == "promote":
            cls.deployments_promote(
                args.path,
                args.from_deployment,
                args.to_env,
                args.message,
                force=args.force,
                output_json=args.json,
                dry_run=args.dry_run,
            )
        elif args.deployments_subcommand == "rollback":
            cls.deployments_rollback(
                args.path,
                args.to_deployment,
                args.message,
                force=args.force,
                output_json=args.json,
                dry_run=args.dry_run,
            )
        elif args.deployments_subcommand == "experiment":
            if args.experiment_subcommand == "start":
                cls.experiment_start(
                    args.path,
                    args.name,
                    args.branch,
                    args.traffic,
                    output_json=args.json,
                )
            elif args.experiment_subcommand == "list":
                cls.experiment_list(
                    args.path,
                    args.limit,
                    offset=args.offset,
                    output_json=args.json,
                )
            elif args.experiment_subcommand == "active":
                cls.experiment_active(args.path, output_json=args.json)
            elif args.experiment_subcommand == "update":
                cls.experiment_update(
                    args.path,
                    experiment=args.experiment,
                    name=args.name,
                    traffic_percentage=args.traffic,
                    output_json=args.json,
                )
            elif args.experiment_subcommand == "end":
                cls.experiment_end(
                    args.path,
                    experiment=args.experiment,
                    chosen_branch=args.chosen_branch,
                    force=args.force,
                    acknowledge_experiment=args.acknowledge_experiment,
                    output_json=args.json,
                )

    # ── helpers ──────────────────────────────────────────────────────

    @staticmethod
    def _resolve_included_deployments(
        sandbox_versions: list[dict[str, Any]],
        target_hash: str,
        predecessor_hash: str | None,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Slice sandbox history to find deployments between two versions.

        For promotions (target is newer), returns deployments from target
        to predecessor (target inclusive, predecessor exclusive).
        For rollbacks (target is older), returns deployments from predecessor
        to target (predecessor inclusive, target exclusive) — the versions
        being reverted.

        Args:
            sandbox_versions: Full sandbox deployment list (newest first).
            target_hash: Version hash of the target deployment.
            predecessor_hash: Version hash of the deployment being replaced
                in the target env, or None if this is the first deployment.

        Returns:
            Tuple of (included deployments, is_rollback).
        """
        target_idx = next(
            (i for i, v in enumerate(sandbox_versions) if v.get("version_hash") == target_hash),
            None,
        )
        if target_idx is None:
            return [], False

        if not predecessor_hash:
            return sandbox_versions[target_idx:], False

        pred_idx = next(
            (
                i
                for i, v in enumerate(sandbox_versions)
                if v.get("version_hash") == predecessor_hash
            ),
            None,
        )
        if pred_idx is None:
            return sandbox_versions[target_idx:], False

        if pred_idx < target_idx:
            return sandbox_versions[pred_idx:target_idx], True

        return sandbox_versions[target_idx:pred_idx], False

    # ── deployment handlers ─────────────────────────────────────────

    @classmethod
    def deployments_list(
        cls,
        base_path: str,
        environment: Optional[str] = None,
        limit: Optional[int] = None,
        offset: int = 0,
        version_hash: str = None,
        output_json: bool = False,
        details: bool = False,
    ) -> None:
        """List deployment history for the project.

        By default shows all deployments for live on projects using simplified
        deployments, and for sandbox otherwise. Pass version_hash to start the listing
        from a specific version. Use details for full per-deployment metadata.

        Args:
            base_path: Base path for the project.
            environment: Environment to query — sandbox, pre-release, or live. Defaults
                to the environment holding the project's deployments.
            limit: Maximum number of versions to show. Shows all by default.
            offset: Number of versions to skip before showing results.
            version_hash: Start listing from this version hash (overrides offset).
            output_json: If True, print result as JSON instead of rich text.
            details: If True, print full metadata for each deployment.
        """
        from poly.output.console import paged_output, plain, print_deployments

        project = load_project(base_path, output_json=output_json)
        if environment is None:
            environment = "live" if project.using_simplified_deployments else "sandbox"
        versions, active_deployment_hashes = project.get_deployments(client_env=environment)

        if not versions and not output_json:
            plain("[muted]No versions found.[/muted]")
            return

        if version_hash:
            version_hash = version_hash[:9]
            version_idx = next(
                (
                    i
                    for i, v in enumerate(versions)
                    if (v.get("version_hash") or "")[:9] == version_hash
                ),
                None,
            )
            if version_idx is None:
                fail(f"Version hash '{version_hash}' not found.", output_json)
            offset = version_idx

        end = offset + limit if limit is not None else None
        versions = versions[offset:end]
        if output_json:
            json_output = {
                "versions": versions,
                "active_deployment_hashes": active_deployment_hashes,
            }
            json_print(json_output)
        else:
            with paged_output():
                print_deployments(versions, active_deployment_hashes, details=details)

    @classmethod
    def deployments_show(
        cls,
        base_path: str,
        version_hash: str,
        environment: Optional[str] = None,
        output_json: bool = False,
    ) -> None:
        """Show detailed metadata and included deployments for a single deployment.

        Displays the deployment record and the sandbox deployments included since the
        previous version in the given environment. Sandbox remains the source of truth
        for the linear version history — pre-release/live promotions carry the same
        version hashes forward. Deployments made under simplified deployments never
        reached sandbox, so nothing is bundled into them and the included list is empty;
        a project's older pre-migration promotions still resolve normally.

        Args:
            base_path: Base path for the project.
            version_hash: Full or prefix hash of the target deployment.
            environment: Environment to query (sandbox, pre-release, live). Defaults to
                the environment holding the project's deployments.
            output_json: If True, emit machine-readable JSON.
        """
        from poly.output.console import print_deployment_show

        project = load_project(base_path, output_json=output_json)
        if environment is None:
            environment = "live" if project.using_simplified_deployments else "sandbox"
        env_versions, active_deployment_hashes = project.get_deployments(client_env=environment)

        if not env_versions:
            fail("No versions found.", output_json)

        version_hash = version_hash[:9]
        version_idx = next(
            (
                i
                for i, v in enumerate(env_versions)
                if (v.get("version_hash") or "")[:9] == version_hash
            ),
            None,
        )
        if version_idx is None:
            fail(f"Version hash '{version_hash}' not found.", output_json)

        deployment = env_versions[version_idx]
        target_full_hash = deployment.get("version_hash", "")

        # Find predecessor in the same environment (next entry in the env list)
        predecessor_full_hash = None
        if version_idx < len(env_versions) - 1:
            predecessor_full_hash = env_versions[version_idx + 1].get("version_hash", "")

        # Resolve included deployments from the environment holding the linear history
        if environment == "sandbox":
            history_versions = env_versions
        else:
            history_versions, _ = project.get_deployments(client_env="sandbox")

        included, is_rollback = cls._resolve_included_deployments(
            history_versions, target_full_hash, predecessor_full_hash
        )

        if output_json:
            json_print(
                {
                    "success": True,
                    "deployment": deployment,
                    "active_deployment_hashes": active_deployment_hashes,
                    "included_deployments": included,
                    "is_rollback": is_rollback,
                }
            )
            return

        print_deployment_show(deployment, active_deployment_hashes, included, is_rollback)

    @classmethod
    def deployments_promote(
        cls,
        base_path: str,
        from_deployment: str,
        to_env: str,
        message: Optional[str] = None,
        force: bool = False,
        output_json: bool = False,
        dry_run: bool = False,
    ) -> None:
        """Promote a deployment to a different environment.

        Args:
            base_path: Base path for the project.
            from_deployment: Version hash of the deployment to promote.
            to_env: Target environment to promote to — pre-release or live.
            force: If True, bypass confirmation prompt.
            message: Optional deployment message to include with the promotion (defaults to original deployment message).
            output_json: If True, print result as JSON instead of rich text.
            dry_run: If True, show what would be promoted without actually promoting.
        """
        import questionary

        from poly.output.console import error, plain, print_deployments, success, warning

        project = load_project(base_path, output_json=output_json)

        result: dict = {"success": False, "to_env": to_env}
        deployment_hash = None

        # Under simplified deployments the sandbox -> pre-release -> live ladder no
        # longer exists: merging to main deploys straight to live, and sandbox is
        # frozen at its pre-migration state. The platform does not reject promotions,
        # so without this guard promoting would republish stale content to production.
        if project.using_simplified_deployments:
            msg = (
                "'poly deployments promote' is not available for projects using simplified"
                " deployments. Merging to main deploys directly to live."
            )
            if output_json:
                json_print({**result, "error": msg})
            else:
                error(msg)
            sys.exit(1)

        if to_env not in ["pre-release", "live"]:
            msg = f"Invalid target environment '{to_env}'. Must be 'pre-release' or 'live'."
            if output_json:
                json_print({**result, "error": msg})
            else:
                error(msg)
            sys.exit(1)

        if to_env == "live":
            search_env = "pre-release"
        else:
            search_env = "sandbox"
        versions, active_deployment_hashes = project.get_deployments(search_env)

        # Resolve from_deployment to full version hash
        if from_deployment in active_deployment_hashes:
            deployment_hash = active_deployment_hashes[from_deployment]
        else:
            deployment_hash = from_deployment

        deployment_version = next(
            (v for v in versions if (v.get("version_hash") or "")[:9] == deployment_hash[:9]),
            None,
        )

        if not deployment_version:
            msg = f"Deployment '{from_deployment}' not found in {search_env}."
            if output_json:
                json_print({**result, "error": msg})
            else:
                error(msg)
            sys.exit(1)

        deployment_metadata = deployment_version.get("deployment_metadata", {})
        deployment_message = deployment_metadata.get("deployment_message")

        result["from_hash"] = deployment_version.get("version_hash", "")
        result["message"] = message or deployment_message or ""

        # Resolve included deployments using sandbox as the linear history
        target_full_hash = deployment_version.get("version_hash", "")
        predecessor_hash = active_deployment_hashes.get(to_env)

        if search_env == "sandbox":
            sandbox_versions = versions
        else:
            sandbox_versions, _ = project.get_deployments("sandbox")

        included, is_rollback = cls._resolve_included_deployments(
            sandbox_versions, target_full_hash, predecessor_hash
        )
        result["included_deployments"] = included

        if not output_json:
            plain(f"Promoting hash [bold]{result['from_hash'][:9]}[/bold] to [info]{to_env}[/info]")
            if is_rollback:
                plain(f"Rolling back to an earlier version: {deployment_message or '-'}")
            elif not predecessor_hash:
                plain(f"First deployment to {to_env}.")
            if included:
                label = "Reverting deployments" if is_rollback else "Included deployments"
                plain(f"{label} ({len(included)}):")
                print_deployments(included, {})

        if dry_run:
            if output_json:
                json_print({**result, "success": True, "dry_run": True})
            else:
                plain("[dim]Dry run — no changes were made.[/dim]")
            return

        if not output_json and not force:
            if not questionary.confirm(
                "Confirm Deployment?", default=False, auto_enter=False
            ).ask():
                warning("Aborted.")
                sys.exit(0)

            if not message:
                message = questionary.text("Deployment message (default: merge message):").ask()
                result["message"] = message or deployment_message or ""

        try:
            project.promote_deployment(
                deployment_version.get("id"), to_env, message=result["message"]
            )
            if output_json:
                json_print({**result, "success": True})
            else:
                success(f"Deployment {from_deployment} promoted to {to_env}.")
        except Exception as e:
            if output_json:
                json_print({**result, "error": str(e)})
            else:
                error(f"Failed to promote deployment: {e}")
            sys.exit(1)

    @classmethod
    def deployments_rollback(
        cls,
        base_path: str,
        deployment: str,
        message: Optional[str] = None,
        force: bool = False,
        output_json: bool = False,
        dry_run: bool = False,
    ) -> None:
        """Rollback main to a previous deployment.

        Targets live for projects using simplified deployments — where main tracks live
        and the platform only accepts live rollback targets — and sandbox otherwise.
        """
        import questionary

        from poly.output.console import error, plain, print_deployments, success, warning

        project = load_project(base_path, output_json=output_json)

        environment = "live" if project.using_simplified_deployments else "sandbox"
        versions, active_deployment_hashes = project.get_deployments(environment)

        # Resolve deployment to full version hash
        if deployment in active_deployment_hashes:
            deployment_hash = active_deployment_hashes[deployment]
        else:
            deployment_hash = deployment

        deployment_version = next(
            (v for v in versions if v.get("version_hash", "")[:9] == deployment_hash[:9]),
            None,
        )

        if not deployment_version:
            msg = f"Deployment '{deployment}' not found in {environment}."
            if output_json:
                json_print({"success": False, "error": msg})
            else:
                error(msg)
            sys.exit(1)

        deployment_metadata = deployment_version.get("deployment_metadata", {})
        deployment_message = deployment_metadata.get("deployment_message")

        # Resolve reverted deployments (current deployment -> target)
        target_full_hash = deployment_version.get("version_hash", "")
        current_hash = active_deployment_hashes.get(environment)
        reverted, _ = cls._resolve_included_deployments(versions, current_hash, target_full_hash)

        result = {
            "success": False,
            "target_hash": target_full_hash,
            "message": message or deployment_message or "",
            "reverted_deployments": reverted,
        }

        if not output_json:
            plain(
                f"Rolling back {environment} to deployment "
                f"'[bold]{target_full_hash[:9]}[/bold]: {deployment_message or '-'}'"
            )
            if reverted:
                plain(f"Reverting deployments ({len(reverted)}):")
                print_deployments(reverted, {})

        if dry_run:
            if output_json:
                json_print({**result, "success": True, "dry_run": True})
            else:
                plain("[dim]Dry run — no changes were made.[/dim]")
            return

        if not output_json and not force:
            if not questionary.confirm("Confirm Rollback?", default=False, auto_enter=False).ask():
                warning("Aborted.")
                sys.exit(0)

        try:
            project.rollback_deployment(
                deployment_version.get("id"), message=message or deployment_message or ""
            )
            if output_json:
                json_print({**result, "success": True})
            else:
                success(f"{environment.capitalize()} rolled back to deployment {deployment}.")
        except Exception as e:
            if output_json:
                json_print({**result, "error": str(e)})
            else:
                error(f"Failed to rollback deployment: {e}")
            sys.exit(1)

    # ── Experiments ──────────────────────────────────────────────────

    @staticmethod
    def _default_experiment_name() -> str:
        """Generate a default experiment name matching the Agent Studio UI format."""
        from datetime import datetime

        now = datetime.now()
        day = now.day
        if 11 <= day <= 13:
            suffix = "th"
        else:
            suffix = {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
        return f"{day}{suffix} {now.strftime('%B %Y')} Experiment {now.strftime('%H:%M')}"

    @staticmethod
    def _select_running_experiment(
        project: "AgentStudioProject", experiment: str | None, output_json: bool
    ) -> tuple[dict, list[dict]]:
        """Pick the running experiment to act on, exiting if there is none to pick.

        Args:
            project: The loaded project.
            experiment: ID or name given with --experiment, if any.
            output_json: If True, never prompt.

        Returns:
            The chosen experiment and the other running experiments.
        """
        import questionary

        from poly.output.console import warning

        running = project.get_running_experiments()
        if not running:
            fail("No active experiment found for this project.", output_json)
        if experiment is not None:
            # Names aren't unique, so an ID match wins and an ambiguous name is refused.
            matches = [e for e in running if e.get("id") == experiment] or [
                e for e in running if e.get("name") == experiment
            ]
            if not matches:
                fail(f"No running experiment found with ID or name '{experiment}'.", output_json)
            if len(matches) > 1:
                ids = ", ".join(e["id"] for e in matches)
                fail(
                    f"More than one running experiment is named '{experiment}'."
                    f" Pass one of their IDs to --experiment instead: {ids}.",
                    output_json,
                )
            chosen = matches[0]
        elif len(running) == 1:
            chosen = running[0]
        elif output_json:
            fail("--experiment is required when more than one experiment is running.", output_json)
        else:
            chosen = questionary.select(
                "Select experiment:",
                choices=[
                    questionary.Choice(title=f"{e.get('name')} ({e['id']})", value=e)
                    for e in running
                ],
            ).ask()
            if not chosen:
                warning("Aborted.")
                sys.exit(0)
        return chosen, [e for e in running if e is not chosen]

    @classmethod
    def experiment_start(
        cls,
        base_path: str,
        name: str | None,
        branch: str | None,
        traffic_percentage: int | None,
        output_json: bool = False,
    ) -> None:
        """Start a new experiment."""
        import questionary

        from poly.cli_commands.shared import require_experiments_enabled
        from poly.output.console import error, print_experiment_detail, success, warning

        project = load_project(base_path, output_json=output_json)
        require_experiments_enabled(project, output_json=output_json)

        # -- name --
        if name is None:
            if output_json:
                msg = "--name is required when using --json."
                json_print({"success": False, "error": msg})
                sys.exit(1)
            default_name = cls._default_experiment_name()
            name = questionary.text("Experiment name:", default=default_name).ask()
            if name is None:
                warning("Aborted.")
                sys.exit(0)

        if not name.strip():
            msg = "Experiment name is required and cannot be empty."
            if output_json:
                json_print({"success": False, "error": msg})
            else:
                error(msg)
            sys.exit(1)

        # -- branch --
        try:
            _, branches = project.get_branches()
        except Exception as e:
            msg = f"Failed to fetch branches: {e}"
            if output_json:
                json_print({"success": False, "error": msg})
            else:
                error(msg)
            sys.exit(1)

        # The platform rejects 'main', child branches and diverged branches as the variant.
        def _is_top_level(meta: dict) -> bool:
            return meta.get("parentBranchId") in (None, "main")

        def _is_synced(meta: dict) -> bool:
            return not meta.get("isDiverged")

        eligible = [
            n
            for n, meta in branches.items()
            if n != "main" and _is_top_level(meta) and _is_synced(meta)
        ]

        if branch is None:
            if output_json:
                msg = "--branch is required when using --json."
                json_print({"success": False, "error": msg})
                sys.exit(1)
            # A branch can be the variant of only one running experiment.
            under_test = {
                v.get("branch_id")
                for e in project.get_running_experiments()
                for v in e.get("versions") or []
                if v.get("kind") != "control"
            }
            taken = [n for n in eligible if branches[n].get("branchId") in under_test]
            eligible = [n for n in eligible if n not in taken]
            if not eligible and taken:
                error(
                    f"No eligible branches found — {', '.join(sorted(taken))} already under"
                    " test in a running experiment. End that experiment or create another"
                    " branch to test as a variant."
                )
                sys.exit(1)
            if not eligible:
                diverged = [
                    n
                    for n, meta in branches.items()
                    if n != "main" and _is_top_level(meta) and not _is_synced(meta)
                ]
                if diverged:
                    names = ", ".join(sorted(diverged))
                    if len(diverged) == 1:
                        error(
                            f"No eligible branches found — '{names}' is diverged from its"
                            " parent. Switch to it and run 'poly branch sync' before"
                            " testing it as a variant."
                        )
                    else:
                        error(
                            f"No eligible branches found — {names} are diverged from their"
                            " parents. Switch to each and run 'poly branch sync' before"
                            " testing it as a variant."
                        )
                else:
                    error("No eligible branches found. Create a branch to test as a variant first.")
                sys.exit(1)
            branch = questionary.select(
                "Select branch (variant):",
                choices=[questionary.Choice(title=n, value=n) for n in eligible],
            ).ask()
            if not branch:
                warning("Aborted.")
                sys.exit(0)
        elif branch == "main":
            msg = "Cannot test 'main' against itself — choose a different branch as the variant."
            if output_json:
                json_print({"success": False, "error": msg})
            else:
                error(msg)
            sys.exit(1)
        else:
            branch_meta = branches.get(branch)
            if branch_meta is not None and not _is_top_level(branch_meta):
                msg = (
                    f"Branch '{branch}' is not a top-level branch — only a top-level"
                    " branch can be tested as a variant."
                )
                if output_json:
                    json_print({"success": False, "error": msg})
                else:
                    error(msg)
                sys.exit(1)
            elif branch_meta is not None and not _is_synced(branch_meta):
                msg = (
                    f"Branch '{branch}' is diverged from its parent. Switch to it and run"
                    " 'poly branch sync' before testing it as a variant."
                )
                if output_json:
                    json_print({"success": False, "error": msg})
                else:
                    error(msg)
                sys.exit(1)

        branch_id = resolve_branch_id(branches, branch)
        if not branch_id:
            msg = f"No branch found named '{branch}'."
            if output_json:
                json_print({"success": False, "error": msg})
            else:
                error(msg)
            sys.exit(1)

        # -- traffic --
        if traffic_percentage is None:
            if output_json:
                msg = "--traffic is required when using --json."
                json_print({"success": False, "error": msg})
                sys.exit(1)
            traffic_input = questionary.text(
                "Traffic percentage for variant (1-99):", default="50"
            ).ask()
            if traffic_input is None:
                warning("Aborted.")
                sys.exit(0)
            try:
                traffic_percentage = int(traffic_input)
            except ValueError:
                error("Traffic percentage must be an integer.")
                sys.exit(1)

        if not 1 <= traffic_percentage <= 99:
            msg = "Traffic percentage must be an integer between 1 and 99."
            if output_json:
                json_print({"success": False, "error": msg})
            else:
                error(msg)
            sys.exit(1)

        result = project.create_experiment(name.strip(), branch_id, traffic_percentage)
        # The create response doesn't include per-version details (a gap in the
        # platform API) — re-fetch by ID so callers see the control/variant split.
        experiment_id = result.get("id")
        if experiment_id:
            result = project.get_experiment(experiment_id)
        if output_json:
            json_print({"success": True, "experiment": result})
        else:
            success("Experiment started.")
            branch_map = fetch_branch_id_map(project)
            print_experiment_detail(result, branches=branch_map)

    @classmethod
    def experiment_list(
        cls,
        base_path: str,
        limit: int = 10,
        offset: int | None = None,
        output_json: bool = False,
    ) -> None:
        """List experiments for the project."""
        from poly.cli_commands.shared import require_experiments_enabled
        from poly.output.console import paged_output, print_experiments

        project = load_project(base_path, output_json=output_json)
        require_experiments_enabled(project, output_json=output_json)

        experiments = project.list_experiments(limit=limit, offset=offset)
        if output_json:
            json_print({"success": True, "experiments": experiments})
        else:
            branch_map = fetch_branch_id_map(project) if experiments else {}
            with paged_output():
                print_experiments(experiments, branches=branch_map)

    @classmethod
    def experiment_active(
        cls,
        base_path: str,
        output_json: bool = False,
    ) -> None:
        """Show the currently running experiments."""
        from poly.cli_commands.shared import require_experiments_enabled
        from poly.output.console import print_experiment_detail

        project = load_project(base_path, output_json=output_json)
        require_experiments_enabled(project, output_json=output_json)

        experiments = project.get_running_experiments()
        if output_json:
            json_print({"success": True, "experiments": experiments})
        elif not experiments:
            print_experiment_detail(None)
        else:
            branch_map = fetch_branch_id_map(project)
            for experiment in experiments:
                print_experiment_detail(experiment, branches=branch_map)

    @classmethod
    def experiment_update(
        cls,
        base_path: str,
        experiment: str | None = None,
        name: str | None = None,
        traffic_percentage: int | None = None,
        output_json: bool = False,
    ) -> None:
        """Update the name and/or traffic split for a running experiment."""
        import questionary

        from poly.cli_commands.shared import require_experiments_enabled
        from poly.output.console import error, print_experiment_detail, success, warning

        project = load_project(base_path, output_json=output_json)
        require_experiments_enabled(project, output_json=output_json)

        experiment, _ = cls._select_running_experiment(project, experiment, output_json)

        versions = experiment.get("versions") or []
        variant_version = next((v for v in versions if v.get("kind") != "control"), None)
        variant_branch_id = (variant_version or {}).get("branch_id")

        if name is None and traffic_percentage is None:
            if output_json:
                msg = "At least one of --name or --traffic is required when using --json."
                json_print({"success": False, "error": msg})
                sys.exit(1)
            current = str((variant_version or {}).get("traffic_percentage", 50))
            traffic_input = questionary.text(
                "Traffic percentage for variant (1-99):", default=current
            ).ask()
            if traffic_input is None:
                warning("Aborted.")
                sys.exit(0)
            try:
                traffic_percentage = int(traffic_input)
            except ValueError:
                error("Traffic percentage must be an integer.")
                sys.exit(1)

        if traffic_percentage is not None and not 1 <= traffic_percentage <= 99:
            msg = "Traffic percentage must be an integer between 1 and 99."
            if output_json:
                json_print({"success": False, "error": msg})
            else:
                error(msg)
            sys.exit(1)

        result = project.update_experiment(
            experiment["id"],
            name=name,
            # The project requires branch_id and traffic_percentage together.
            branch_id=variant_branch_id if traffic_percentage is not None else None,
            traffic_percentage=traffic_percentage,
        )
        if output_json:
            json_print({"success": True, "experiment": result})
        else:
            success("Experiment updated.")
            branch_map = fetch_branch_id_map(project)
            print_experiment_detail(result, branches=branch_map)

    @classmethod
    def experiment_end(
        cls,
        base_path: str,
        experiment: str | None = None,
        chosen_branch: str | None = None,
        force: bool = False,
        acknowledge_experiment: bool = False,
        output_json: bool = False,
    ) -> None:
        """End a running experiment and choose the winning branch."""
        import questionary

        from poly.cli_commands.shared import require_experiments_enabled
        from poly.output.console import error, info, success, warning

        project = load_project(base_path, output_json=output_json)
        require_experiments_enabled(project, output_json=output_json)

        experiment, others = cls._select_running_experiment(project, experiment, output_json)

        experiment_id = experiment["id"]
        experiment_name = experiment.get("name") or experiment_id
        versions = experiment.get("versions") or []
        try:
            _, branches = project.get_branches()
        except Exception as e:
            msg = f"Failed to fetch branches: {e}"
            if output_json:
                json_print({"success": False, "error": msg})
            else:
                error(msg)
            sys.exit(1)

        branch_map = branch_id_map(branches)
        name_to_branch_id = {meta["name"]: bid for bid, meta in branch_map.items()}

        control_version = next((v for v in versions if v.get("kind") == "control"), None)
        variant_version = next((v for v in versions if v.get("kind") != "control"), None)

        def _label(version: dict | None) -> str:
            if not version:
                return "unknown"
            branch_id = version.get("branch_id", "")
            return branch_map.get(branch_id, {}).get("name", branch_id)

        control_label = _label(control_version)
        variant_label = _label(variant_version)

        if not output_json:
            info(f"Active experiment: [bold]{experiment_name}[/bold]")

        if not chosen_branch:
            if output_json:
                json_print(
                    {
                        "success": False,
                        "error": "--chosen-branch is required when using --json.",
                    }
                )
                sys.exit(1)

            choices = [
                questionary.Choice(
                    title=f"Control — {control_label}",
                    value=control_version.get("branch_id") if control_version else None,
                ),
                questionary.Choice(
                    title=f"Variant — {variant_label}",
                    value=variant_version.get("branch_id") if variant_version else None,
                ),
            ]
            chosen_branch_id = questionary.select(
                "Choose the winning branch (it will receive all live traffic):",
                choices=choices,
            ).ask()
            if not chosen_branch_id:
                warning("Aborted.")
                sys.exit(0)
        else:
            chosen_branch_id = name_to_branch_id.get(chosen_branch)
            if not chosen_branch_id:
                msg = f"No branch found named '{chosen_branch}'."
                if output_json:
                    json_print({"success": False, "error": msg})
                else:
                    error(msg)
                sys.exit(1)
            # Ending redeploys the winner to live, so only the experiment's own branches qualify.
            experiment_branch_ids = {v.get("branch_id") for v in versions}
            if chosen_branch_id not in experiment_branch_ids:
                msg = (
                    f"Branch '{chosen_branch}' is not part of this experiment. Choose the"
                    f" control ('{control_label}') or the variant ('{variant_label}')."
                )
                if output_json:
                    json_print({"success": False, "error": msg})
                else:
                    error(msg)
                sys.exit(1)

        winner_label = branch_map.get(chosen_branch_id, {}).get("name", chosen_branch_id)

        # A variant win deploys to live, changing what the other experiments compare against.
        variant_wins = bool(variant_version) and chosen_branch_id == variant_version.get(
            "branch_id"
        )
        needs_acknowledgement = variant_wins and bool(others) and not acknowledge_experiment
        if needs_acknowledgement:
            other_names = ", ".join(f"'{e.get('name')}'" for e in others)
            msg = (
                f"Other experiments are running ({other_names}). Ending with the variant as"
                " winner deploys it to live, changing the version they compare against,"
                " which may affect their results."
            )
            if output_json or force:
                fail(
                    f"{msg} Re-run with --acknowledge-experiment, or end them first.",
                    output_json,
                )
            warning(msg)

        if not output_json and not force:
            if not questionary.confirm(
                f"End experiment and send all live traffic to '{winner_label}'?",
                default=False,
                auto_enter=False,
            ).ask():
                warning("Aborted.")
                sys.exit(0)

        result = project.end_experiment(
            experiment_id,
            chosen_branch_id,
            acknowledge_active_experiment=acknowledge_experiment or needs_acknowledgement,
        )

        if output_json:
            json_print({"success": True, "experiment": result})
        else:
            success(f"Experiment '{experiment_name}' ended. Winner: {winner_label}")
            if variant_version and chosen_branch_id == variant_version.get("branch_id"):
                info("The variant branch has been redeployed to live.")
