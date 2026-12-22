from __future__ import annotations

try:
    import rich_click as click
except ImportError:
    import click

from pathlib import Path
from click.shell_completion import get_completion_class

from linkar import __version__
from linkar.runtime.discovery import discover
from linkar.cli_support.common import (
    load_project_or_discover,
    handle_linkar_errors,
    resolve_project_init_target,
    shell_complete_filesystem_ref,
    shell_complete_template_ref,
)
from linkar.cli_support.run_commands import (
    DynamicRenderGroup,
    DynamicRunGroup,
    raw_run_command,
    render_raw_command,
)
from linkar.core import (
    add_global_pack,
    add_project_pack,
    adopt_run_into_project,
    clear_global_author,
    clear_project_author,
    clean_project_artifacts,
    collect_run_outputs,
    discover_project,
    get_active_global_pack_entry,
    get_active_pack_entry,
    get_global_author,
    get_project_author,
    global_config_path,
    init_project,
    inspect_run,
    latest_project_run,
    list_configured_packs,
    list_global_packs,
    list_project_runs,
    list_templates,
    load_project,
    project_pack_status,
    remove_global_pack,
    remove_project_pack,
    prune_project_runs,
    remove_project_run,
    select_project_runs,
    set_global_author,
    set_project_author,
    set_active_global_pack,
    set_active_pack,
    test_template,
    update_global_pack,
    update_project_pack,
    validate_pack,
)
from linkar.errors import ProjectValidationError
from linkar.mcp_server import main as serve_mcp
from linkar.runtime.projects import missing_project_error
from linkar.server import parse_api_token_specs, serve
from linkar.ui import CliUI
from linkar.updates.service import perform_update

if hasattr(click, "rich_click"):
    click.rich_click.STYLE_OPTION = "bold cyan"
    click.rich_click.STYLE_SWITCH = "bold bright_cyan"
    click.rich_click.STYLE_COMMAND = "bold green"
    click.rich_click.STYLE_ARGUMENT = "bold yellow"
    click.rich_click.STYLE_METAVAR = "bold magenta"
    click.rich_click.STYLE_USAGE = "bold white"
    click.rich_click.STYLE_USAGE_COMMAND = "bold cyan"
    click.rich_click.STYLE_HELPTEXT = ""
    click.rich_click.STYLE_OPTION_HELP = ""
    click.rich_click.STYLE_OPTION_DEFAULT = "dim"
    click.rich_click.STYLE_REQUIRED_SHORT = "bold red"
    click.rich_click.ERRORS_SUGGESTION = "Use [bold cyan]-h[/bold cyan] or [bold cyan]--help[/bold cyan] for more details."


ROOT_HELP_EPILOG = (
    "Examples:\n"
    "  linkar project init --name study\n"
    "  linkar pack add /path/to/project-pack\n"
    "  linkar run simple_echo --pack ./examples/packs/basic --param name=Linkar\n"
    "  linkar render demultiplex --outdir ./demux_bundle\n"
    "  linkar collect ./demux_bundle\n"
    "  linkar test fastqc\n"
    "  \n"
    "  linkar project latest methods\n"
    "  linkar project prune --dry-run\n"
    "  \n"
    "  linkar serve --port 8000 --api-token local-dev:read,resolve,execute\n\n"
    "  linkar mcp serve\n\n"
    "Linkar keeps the CLI thin over the same core semantics used by the local API."
)


@click.group(
    context_settings={"help_option_names": ["-h", "--help"]},
    invoke_without_command=True,
    epilog=ROOT_HELP_EPILOG,
)
@click.version_option(__version__, prog_name="linkar")
@click.pass_context
def app(ctx: click.Context) -> None:
    """Run reusable computational templates with a human-friendly CLI and machine-readable local state."""
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())
        ctx.exit(0)


@app.command("discover")
@click.argument("source", required=False)
@click.option("--query", default="", help="Filter matches by name.")
@click.option("--limit", default=20, type=click.IntRange(1, 100), show_default=True)
@click.option("--format", "output_format", type=click.Choice(["rich", "json", "yaml"]), default="rich")
@handle_linkar_errors
def discover_command(source: str | None, query: str, limit: int, output_format: str, ui: CliUI) -> None:
    """List configured discovery sources or matching directories."""
    report = discover(source, query, limit)
    if output_format != "rich":
        ui.print_data(report, format=output_format)
    elif not report["enabled"]:
        ui.print_text("Discovery disabled. Set LINKAR_DISCOVERY_PROVIDER to a trusted Python file.")
    elif not report["items"]:
        ui.print_text("No matches.")
    else:
        for item in report["items"]:
            ui.print_text(f"{item['name']}\t{item.get('path') or item.get('description')}")


@app.command("status")
@click.option("--project", type=click.Path(), help="Project directory or project.yaml.")
@click.option("--format", "output_format", type=click.Choice(["rich", "json", "yaml"]), default="rich")
@handle_linkar_errors
def status_command(project: str | None, output_format: str, ui: CliUI) -> None:
    """Show recorded states and check project workspace and metadata paths."""
    from linkar.runtime.project_operations import project_status
    report = project_status(project)
    if output_format != "rich":
        ui.print_data(report, format=output_format)
        return
    rows = []
    for item in report["items"]:
        missing = [k for k in ("workspace", "metadata") if not item[k + "_exists"]]
        suffix = " (missing " + ", ".join(missing) + ")" if missing else ""
        rows.append((item["instance_id"], item["state"] + suffix))
    ui.print_summary_panel(report["id"], rows or [("Runs", "None recorded")])


@app.command("updates")
@click.option("--refresh", "refresh_remote", is_flag=True, help="Refresh lightweight remote metadata; never install or qualify updates.")
@click.option("--project", type=click.Path(path_type=str), help="Inspect this Project's attached packs, retaining its locks.")
@click.option("--pack", "packs", multiple=True, help="Also inspect an explicit pack reference.")
@click.option("--format", "output_format", type=click.Choice(["rich", "json", "yaml"]), default="rich", show_default=True)
@handle_linkar_errors
def updates_command(refresh_remote: bool, project: str | None, packs: tuple[str, ...], output_format: str, ui: CliUI) -> None:
    """Inspect cached update availability, optionally refreshing remote metadata."""
    from linkar.updates.information import update_info
    try:
        report = update_info(project=project, packs=packs, refresh_remote=refresh_remote)
    except (OSError, ValueError):
        raise ProjectValidationError("Update metadata could not be read or cached") from None
    if output_format == "rich":
        engine = report["linkar"]
        rows = [("Installed Linkar", engine["installed_version"]),
                ("Latest release", engine.get("latest_version") or "Not checked"),
                ("Metadata", "Stale / unavailable" if engine["stale"] else "Cached / current"),
                ("Qualification", "Not evaluated; use linkar update --check before maintenance")]
        if engine.get("error"):
            rows.append(("Discovery", engine["error"]))
        for pack in report["packs"]:
            rows.append((pack["id"], pack.get("error") or pack["status"]))
        ui.print_summary_panel("Available updates", rows)
    else:
        ui.print_data(report, format=output_format)
    if not report["ok"]:
        raise click.exceptions.Exit(1)


@app.command("update")
@click.option("--all", "all_packs", is_flag=True, help="Also update every registered global pack; retain Project locks.")
@click.option("--check", is_flag=True, help="Stage and inspect available updates without changing the installation or pack caches.")
@click.option("--format", "output_format", type=click.Choice(["rich", "json", "yaml"]), default="rich", show_default=True)
@handle_linkar_errors
def update_command(all_packs: bool, check: bool, output_format: str, ui: CliUI) -> None:
    """Update this Linkar installation using its original supported installer."""
    result = perform_update(all_packs=all_packs, check=check)
    if output_format == "rich":
        installation = result["linkar"]
        rows = [("Mode", "Check only" if check else "Update"),
                ("Installer", installation["manager"]),
                ("Linkar", f"{installation['before']} -> {installation['target']} ({installation['status']})")]
        if installation.get("message"):
            rows.append(("Installation", installation["message"]))
        for pack in result["packs"]:
            rows.append((str(pack["id"]), f"{pack['status']}: {pack.get('message', pack.get('target_revision', 'checked'))}"))
            if pack.get("compatibility") == "not_declared":
                rows.append((f"{pack['id']} compatibility", "Not declared; structural checks only"))
        if result.get("message"):
            rows.append(("Attention", result["message"]))
        if result.get("receipt"):
            rows.append(("Receipt", result["receipt"]))
        rows.append(("Project locks", "Unchanged"))
        ui.print_summary_panel("Linkar update", rows)
    else:
        ui.print_data(result, format=output_format)
    if not result["ok"]:
        raise click.exceptions.Exit(1)


@app.group("pack")
def pack_group() -> None:
    """Manage packs saved in the active project configuration."""


@app.command("clean")
@click.argument(
    "target",
    required=False,
    default=".",
    type=click.Path(path_type=str, dir_okay=True, file_okay=True),
)
@click.option("--dry-run", is_flag=True, help="Show cleanup candidates without deleting them.")
@click.option("--yes", is_flag=True, help="Delete cleanup candidates without interactive confirmation.")
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["rich", "json", "yaml"]),
    default="rich",
    show_default=True,
    help="Output format.",
)
@handle_linkar_errors
def clean_command(target: str, dry_run: bool, yes: bool, output_format: str, ui: CliUI) -> None:
    """Remove template-declared runtime artifacts from a project or rendered template directory."""
    preview = clean_project_artifacts(target, dry_run=True)
    if dry_run:
        if output_format == "rich":
            ui.print_clean_preview(preview)
        else:
            ui.print_data(preview, format=output_format)
        return
    if preview["count"] and not yes:
        if output_format == "rich":
            ui.print_clean_preview(preview)
        else:
            ui.print_data(preview, format=output_format)
        if not click.confirm(
            "Remove these cleanup item(s)?",
            default=False,
        ):
            raise click.exceptions.Exit(1)
    result = clean_project_artifacts(target, dry_run=False)
    if output_format == "rich":
        ui.print_clean_completed(result)
    else:
        ui.print_data(result, format=output_format)


@app.group("config")
def config_group() -> None:
    """Manage user-level Linkar configuration."""


@config_group.group("pack")
def config_pack_group() -> None:
    """Manage global packs saved in user config."""


@config_pack_group.command("add")
@click.argument("ref")
@click.option("--id", "pack_id", metavar="PACK_ID", help="Stable pack id stored in the global config.")
@click.option("--activate/--no-activate", default=True, show_default=True, help="Make this the active global pack after adding it.")
@handle_linkar_errors
def config_pack_add_command(ref: str, pack_id: str | None, activate: bool, ui: CliUI) -> None:
    """Add a global pack to the user config."""
    result = add_global_pack(ref, pack_id=pack_id, activate=activate)
    ui.print_pack_summary(
        "[accent]Global Pack Added[/accent]",
        pack_id=result["id"],
        ref=result["ref"],
        revision=result.get("revision"),
        active=result.get("active"),
        plain_text=f"{result['id']}\t{result['ref']}",
    )


@config_pack_group.command("list")
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["rich", "json", "yaml"]),
    default="rich",
    show_default=True,
    help="Output format.",
)
@handle_linkar_errors
def config_pack_list_command(output_format: str, ui: CliUI) -> None:
    """List global packs saved in user config."""
    packs = list_global_packs()
    if output_format == "rich":
        ui.print_packs(packs)
        return
    ui.print_data(packs, format=output_format)


@config_pack_group.command("update")
@click.argument("identifier", required=False)
@click.option("--all", "all_packs", is_flag=True, help="Update all configured global packs.")
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["rich", "json", "yaml"]),
    default="rich",
    show_default=True,
    help="Output format.",
)
@handle_linkar_errors
def config_pack_update_command(
    identifier: str | None,
    all_packs: bool,
    output_format: str,
    ui: CliUI,
) -> None:
    """Fetch and fast-forward cached remote global packs."""
    if identifier and all_packs:
        raise ProjectValidationError("Pass either IDENTIFIER or --all, not both")
    results = update_global_pack(identifier, all_packs=all_packs)
    if output_format == "rich":
        ui.print_pack_updates(results)
        return
    ui.print_data(results, format=output_format)


@config_pack_group.command("use")
@click.argument("identifier")
@handle_linkar_errors
def config_pack_use_command(identifier: str, ui: CliUI) -> None:
    """Select the active global pack."""
    result = set_active_global_pack(identifier)
    ui.print_pack_summary(
        "[accent]Global Pack Selected[/accent]",
        pack_id=result["id"],
        ref=result["ref"],
        revision=result.get("revision"),
        active=result.get("active"),
        plain_text=f"{result['id']}\t{result['ref']}",
    )


@config_pack_group.command("remove")
@click.argument("identifier")
@handle_linkar_errors
def config_pack_remove_command(identifier: str, ui: CliUI) -> None:
    """Remove a configured global pack."""
    result = remove_global_pack(identifier)
    ui.print_pack_summary(
        "[accent]Global Pack Removed[/accent]",
        pack_id=result["id"],
        ref=result["ref"],
        revision=result.get("revision"),
        plain_text=f"{result['id']}\t{result['ref']}",
    )


@config_pack_group.command("show")
@handle_linkar_errors
def config_pack_show_command(ui: CliUI) -> None:
    """Show the active global pack."""
    active_entry = get_active_global_pack_entry()
    if active_entry is None:
        raise ProjectValidationError(
            f"No active global pack configured. Add one with 'linkar config pack add REF'. Config file: {global_config_path()}"
        )
    ui.print_pack_summary(
        "[accent]Active Global Pack[/accent]",
        pack_id=active_entry.id,
        ref=active_entry.asset.ref,
        revision=active_entry.asset.revision,
        plain_text=f"{active_entry.id}\t{active_entry.asset.ref}",
        active=True,
    )


@config_group.group("author")
def config_author_group() -> None:
    """Manage default author metadata reused when creating new projects."""


@config_author_group.command("set")
@click.option("--name", "author_name", metavar="NAME", help="Default author name.")
@click.option("--email", "author_email", metavar="EMAIL", help="Default author email.")
@click.option("--organization", metavar="ORG", help="Default author organization.")
@handle_linkar_errors
def config_author_set_command(
    author_name: str | None,
    author_email: str | None,
    organization: str | None,
    ui: CliUI,
) -> None:
    """Set default author metadata in the global Linkar config."""
    ui.print_metadata(
        {
            "author": set_global_author(
                name=author_name,
                email=author_email,
                organization=organization,
            )
        }
    )


@config_author_group.command("show")
@handle_linkar_errors
def config_author_show_command(ui: CliUI) -> None:
    """Show default author metadata from the global Linkar config."""
    ui.print_metadata({"author": get_global_author()})


@config_author_group.command("clear")
@handle_linkar_errors
def config_author_clear_command(ui: CliUI) -> None:
    """Remove default author metadata from the global Linkar config."""
    clear_global_author()
    ui.print_summary_panel(
        "[accent]Author Defaults Cleared[/accent]",
        [("Status", "author defaults cleared")],
        plain_text="author defaults cleared",
    )


@pack_group.command("add")
@click.argument("ref")
@click.option("--id", "pack_id", metavar="PACK_ID", help="Stable pack id stored in project.yaml.")
@click.option("--binding", metavar="REF", help="Binding ref for this pack. Use 'default' for the pack default binding.")
@click.option("--activate/--no-activate", default=True, show_default=True, help="Make this pack the active pack after adding it.")
@click.option(
    "--project",
    type=click.Path(path_type=str, dir_okay=True, file_okay=True),
    help="Project directory or project.yaml path. Defaults to the current directory.",
    show_default=False,
)
@handle_linkar_errors
def pack_add_command(
    ref: str,
    pack_id: str | None,
    binding: str | None,
    activate: bool,
    project: str | None,
    ui: CliUI,
) -> None:
    """Add a pack to the active project."""
    result = add_project_pack(ref, project=project, pack_id=pack_id, binding=binding, activate=activate)
    ui.print_pack_summary(
        "[accent]Project Pack Added[/accent]",
        pack_id=result["id"],
        ref=result["ref"],
        binding=result.get("binding"),
        revision=result.get("revision"),
        active=result.get("active"),
        plain_text=f"{result['id']}\t{result['ref']}",
    )


@pack_group.command("list")
@click.option(
    "--project",
    type=click.Path(path_type=str, dir_okay=True, file_okay=True),
    help="Project directory or project.yaml path. Defaults to the current directory.",
    show_default=False,
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["rich", "json", "yaml"]),
    default="rich",
    show_default=True,
    help="Output format.",
)
@handle_linkar_errors
def pack_list_command(project: str | None, output_format: str, ui: CliUI) -> None:
    """List packs saved in the project configuration."""
    packs = list_configured_packs(project=project)
    if output_format == "rich":
        ui.print_packs(packs)
        return
    ui.print_data(packs, format=output_format)


@pack_group.command("validate")
@click.argument("ref")
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["rich", "json", "yaml"]),
    default="rich",
    show_default=True,
    help="Output format.",
)
@handle_linkar_errors
def pack_validate_command(ref: str, output_format: str, ui: CliUI) -> None:
    """Validate templates and cross-template bindings in a pack."""
    report = validate_pack(ref)
    if output_format == "rich":
        ui.print_summary_panel(
            "[accent]Pack Validation[/accent]",
            [
                ("Pack", report["pack_ref"]),
                ("Templates", report["template_count"]),
                ("Bindings", report["binding_count"]),
                ("Status", "valid" if report["valid"] else "invalid"),
            ],
            plain_text=(
                f"Pack: {report['pack_ref']}\n"
                f"Templates: {report['template_count']}\n"
                f"Bindings: {report['binding_count']}\n"
                f"Status: {'valid' if report['valid'] else 'invalid'}"
            ),
        )
        for issue in report["errors"]:
            ui.print_text(f"ERROR {issue['path']}: {issue['message']} [{issue['code']}]")
    else:
        ui.print_data(report, format=output_format)
    if not report["valid"]:
        raise click.exceptions.Exit(1)


@pack_group.command("status")
@click.option(
    "--check-remote",
    is_flag=True,
    help="Fetch remote refs before comparing the project lock with the latest cached source revision.",
)
@click.option(
    "--templates",
    "include_templates",
    is_flag=True,
    help="Include templates exposed by each configured project pack.",
)
@click.option(
    "--project",
    type=click.Path(path_type=str, dir_okay=True, file_okay=True),
    help="Project directory or project.yaml path. Defaults to the current directory.",
    show_default=False,
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["rich", "json", "yaml"]),
    default="rich",
    show_default=True,
    help="Output format.",
)
@handle_linkar_errors
def pack_status_command(
    check_remote: bool,
    include_templates: bool,
    project: str | None,
    output_format: str,
    ui: CliUI,
) -> None:
    """Show project pack locks and whether updates are known locally or after a remote check."""
    statuses = project_pack_status(project=project, check_remote=check_remote, include_templates=include_templates)
    if output_format == "rich":
        ui.print_pack_status(statuses)
        return
    ui.print_data(statuses, format=output_format)


@pack_group.command("update")
@click.argument("identifier", required=False)
@click.option("--all", "all_packs", is_flag=True, help="Update all configured project packs.")
@click.option(
    "--project",
    type=click.Path(path_type=str, dir_okay=True, file_okay=True),
    help="Project directory or project.yaml path. Defaults to the current directory.",
    show_default=False,
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["rich", "json", "yaml"]),
    default="rich",
    show_default=True,
    help="Output format.",
)
@handle_linkar_errors
def pack_update_command(
    identifier: str | None,
    all_packs: bool,
    project: str | None,
    output_format: str,
    ui: CliUI,
) -> None:
    """Fetch and fast-forward cached remote project packs."""
    if identifier and all_packs:
        raise ProjectValidationError("Pass either IDENTIFIER or --all, not both")
    results = update_project_pack(identifier, project=project, all_packs=all_packs)
    if output_format == "rich":
        ui.print_pack_updates(results)
        return
    ui.print_data(results, format=output_format)


@pack_group.command("use")
@click.argument("identifier")
@click.option(
    "--project",
    type=click.Path(path_type=str, dir_okay=True, file_okay=True),
    help="Project directory or project.yaml path. Defaults to the current directory.",
    show_default=False,
)
@handle_linkar_errors
def pack_use_command(identifier: str, project: str | None, ui: CliUI) -> None:
    """Select the active/default pack for the project."""
    result = set_active_pack(identifier, project=project)
    ui.print_pack_summary(
        "[accent]Project Pack Selected[/accent]",
        pack_id=result["id"],
        ref=result["ref"],
        binding=result.get("binding"),
        revision=result.get("revision"),
        active=result.get("active"),
        plain_text=f"{result['id']}\t{result['ref']}",
    )


@pack_group.command("remove")
@click.argument("identifier")
@click.option(
    "--project",
    type=click.Path(path_type=str, dir_okay=True, file_okay=True),
    help="Project directory or project.yaml path. Defaults to the current directory.",
    show_default=False,
)
@handle_linkar_errors
def pack_remove_command(identifier: str, project: str | None, ui: CliUI) -> None:
    """Remove a configured pack from the project."""
    result = remove_project_pack(identifier, project=project)
    ui.print_pack_summary(
        "[accent]Project Pack Removed[/accent]",
        pack_id=result["id"],
        ref=result["ref"],
        binding=result.get("binding"),
        revision=result.get("revision"),
        plain_text=f"{result['id']}\t{result['ref']}",
    )


@pack_group.command("show")
@click.option(
    "--project",
    type=click.Path(path_type=str, dir_okay=True, file_okay=True),
    help="Project directory or project.yaml path. Defaults to the current directory.",
    show_default=False,
)
@handle_linkar_errors
def pack_show_command(project: str | None, ui: CliUI) -> None:
    """Show the active/default pack for the project."""
    project_obj = load_project_or_discover(project)
    if project_obj is None:
        raise missing_project_error("Showing the active pack")
    active_entry = get_active_pack_entry(project_obj)
    if active_entry is None:
        raise ProjectValidationError("No active pack configured")
    ui.print_pack_summary(
        "[accent]Active Project Pack[/accent]",
        pack_id=active_entry.id,
        ref=active_entry.asset.ref,
        binding=active_entry.binding,
        revision=active_entry.asset.revision,
        active=True,
        plain_text=f"{active_entry.id}\t{active_entry.asset.ref}",
    )


@app.group("project")
def project_group() -> None:
    """Create a Linkar project or inspect run records stored in project.yaml."""


@app.group("mcp")
def mcp_group() -> None:
    """Expose Linkar as a local MCP server for agent clients."""


@mcp_group.command("serve")
def mcp_serve_command() -> None:
    """Start the stdio MCP server."""
    try:
        serve_mcp()
    except RuntimeError as exc:
        raise click.ClickException(str(exc)) from exc


@app.group("completion")
def completion_group() -> None:
    """Print shell completion scripts for supported shells."""


def _print_completion_script(shell: str) -> None:
    cls = get_completion_class(shell)
    if cls is None:
        raise click.ClickException(f"Unsupported shell for completion: {shell}")
    completion = cls(app, {}, "linkar", "_LINKAR_COMPLETE")
    if shell == "fish":
        click.echo(_fish_completion_source(completion))
        return
    click.echo(completion.source())


def _fish_completion_source(completion: click.shell_completion.ShellComplete) -> str:
    variables = completion.source_vars()
    return """function %(complete_func)s;
    set -l response (env %(complete_var)s=fish_complete COMP_WORDS=(commandline -cp) COMP_CWORD=(commandline -t) %(prog_name)s | string collect);
    set -l lines (string split \\n -- "$response");
    set -l index 1;

    while test $index -le (count $lines);
        set -l line "$lines[$index]";
        set index (math $index + 1);
        set -l type;
        set -l value;
        set -l description "_";

        if string match --quiet "*,*" -- "$line";
            set -l fields (string split --max 1 \t -- "$line");
            set -l metadata (string split --max 1 "," -- "$fields[1]");
            set type "$metadata[1]";
            set value "$metadata[2]";
            if test (count $fields) -gt 1;
                set description "$fields[2]";
            end;
        else;
            set type "$line";
            set value "$lines[$index]";
            set index (math $index + 1);
            set description "$lines[$index]";
            set index (math $index + 1);
        end;
        set value (string replace --all "\\n" " " -- "$value");
        set description (string replace --all "\\n" " " -- "$description");

        if test "$type" = "dir";
            __fish_complete_directories "$value";
        else if test "$type" = "file";
            __fish_complete_path "$value";
        else if test "$type" = "plain";
            if test "$description" != "_";
                printf "%%s\\t%%s\\n" "$value" "$description";
            else;
                printf "%%s\\n" "$value";
            end;
        end;
    end;
end;

complete --no-files --command %(prog_name)s --arguments "(%(complete_func)s)";
""" % variables


def _default_completion_install_target(shell: str, rc_file: str | None = None) -> tuple[Path, str]:
    home = Path.home()
    if shell == "bash":
        if rc_file is not None:
            target = Path(rc_file).expanduser().resolve()
            line = 'eval "$(linkar completion bash)"'
            return target, line
        completion_dir = home / ".local" / "share" / "bash-completion" / "completions"
        return completion_dir / "linkar", "$(linkar completion bash)"
    if shell == "zsh":
        if rc_file is not None:
            target = Path(rc_file).expanduser().resolve()
            line = 'eval "$(linkar completion zsh)"'
            return target, line
        completion_dir = home / ".zsh" / "completions"
        return completion_dir / "_linkar", "$(linkar completion zsh)"
    if shell == "fish":
        line = "linkar completion fish | source"
        if rc_file is not None:
            target = Path(rc_file).expanduser().resolve()
            return target, line
        completion_dir = home / ".config" / "fish" / "completions"
        return completion_dir / "linkar.fish", line
    raise click.ClickException(f"Unsupported shell for completion install: {shell}")


def _install_completion(shell: str, *, rc_file: str | None = None, assume_yes: bool = False) -> None:
    target, content = _default_completion_install_target(shell, rc_file=rc_file)
    target.parent.mkdir(parents=True, exist_ok=True)

    existing = target.read_text(encoding="utf-8") if target.exists() else ""
    if content in existing:
        click.echo(str(target))
        return

    if rc_file is not None:
        new_text = existing
        if new_text and not new_text.endswith("\n"):
            new_text += "\n"
        new_text += f'{content}\n'
        prompt = f"Append Linkar {shell} completion setup to {target}?"
    else:
        new_text = content
        if not new_text.endswith("\n"):
            new_text += "\n"
        prompt = f"Write Linkar {shell} completion script to {target}?"

    if not assume_yes and not click.confirm(prompt, default=True):
        raise click.exceptions.Exit(1)

    target.write_text(new_text, encoding="utf-8")
    click.echo(str(target))


@completion_group.command("bash")
def completion_bash_command() -> None:
    """Print the bash completion script."""
    _print_completion_script("bash")


@completion_group.command("zsh")
def completion_zsh_command() -> None:
    """Print the zsh completion script."""
    _print_completion_script("zsh")


@completion_group.command("fish")
def completion_fish_command() -> None:
    """Print the fish completion script."""
    _print_completion_script("fish")


@completion_group.group("install")
def completion_install_group() -> None:
    """Install shell completion for supported shells."""


@completion_install_group.command("bash")
@click.option("--yes", is_flag=True, help="Install without interactive confirmation.")
@click.option(
    "--rc-file",
    type=click.Path(path_type=str, dir_okay=False),
    help="Append eval-based setup to this shell rc file instead of writing a user completion file.",
    show_default=False,
)
def completion_install_bash_command(yes: bool, rc_file: str | None) -> None:
    """Install bash completion in a user-level location."""
    _install_completion("bash", rc_file=rc_file, assume_yes=yes)


@completion_install_group.command("zsh")
@click.option("--yes", is_flag=True, help="Install without interactive confirmation.")
@click.option(
    "--rc-file",
    type=click.Path(path_type=str, dir_okay=False),
    help="Append eval-based setup to this shell rc file instead of writing a user completion file.",
    show_default=False,
)
def completion_install_zsh_command(yes: bool, rc_file: str | None) -> None:
    """Install zsh completion in a user-level location."""
    _install_completion("zsh", rc_file=rc_file, assume_yes=yes)


@completion_install_group.command("fish")
@click.option("--yes", is_flag=True, help="Install without interactive confirmation.")
@click.option(
    "--rc-file",
    type=click.Path(path_type=str, dir_okay=False),
    help="Append source-based setup to this shell rc file instead of writing a user completion file.",
    show_default=False,
)
def completion_install_fish_command(yes: bool, rc_file: str | None) -> None:
    """Install fish completion in a user-level location."""
    _install_completion("fish", rc_file=rc_file, assume_yes=yes)


@project_group.command("init")
@click.argument("path", required=False)
@click.option(
    "--name",
    metavar="PROJECT_NAME",
    help="Create a new directory with this name and use it as the project id unless --id is set.",
)
@click.option(
    "--id",
    "project_id",
    metavar="PROJECT_ID",
    help="Project identifier to write into project.yaml. Defaults to the directory name.",
)
@click.option("--author-name", metavar="NAME", help="Project author name. Defaults to the configured global author.")
@click.option("--author-email", metavar="EMAIL", help="Project author email. Defaults to the configured global author.")
@click.option(
    "--author-organization",
    metavar="ORG",
    help="Project author organization. Defaults to the configured global author.",
)
@click.option(
    "--adopt",
    "adopt_runs",
    multiple=True,
    type=click.Path(path_type=str, dir_okay=True, file_okay=True),
    help="Existing Linkar run directory or metadata JSON file to import into the new project. Legacy .linkar/meta.json files are supported. Repeat to adopt more than one run.",
    show_default=False,
)
@handle_linkar_errors
def project_init(
    path: str | None,
    name: str | None,
    project_id: str | None,
    author_name: str | None,
    author_email: str | None,
    author_organization: str | None,
    adopt_runs: tuple[str, ...],
    ui: CliUI,
) -> None:
    """Create project.yaml in the target directory. Use --name to create a new directory automatically."""
    target_path, implied_id = resolve_project_init_target(path, name)
    author = dict(get_global_author() or {})
    if author_name is not None:
        author["name"] = author_name
    if author_email is not None:
        author["email"] = author_email
    if author_organization is not None:
        author["organization"] = author_organization
    project_path = init_project(
        target_path,
        project_id=project_id or implied_id,
        author=author or None,
    )
    for run_ref in adopt_runs:
        adopt_run_into_project(run_ref, project=project_path.parent)
    resolved_id = project_id or implied_id or Path(target_path).resolve().name
    ui.print_project_created(project_path, resolved_id)


@project_group.command("adopt-run")
@click.argument("run_ref", nargs=-1)
@click.option(
    "--project",
    type=click.Path(path_type=str, dir_okay=True, file_okay=True),
    help="Project directory or project.yaml path. Defaults to the current directory.",
    show_default=False,
)
@handle_linkar_errors
def project_adopt_run_command(run_ref: tuple[str, ...], project: str | None, ui: CliUI) -> None:
    """Import existing Linkar run directories into the active project index."""
    if not run_ref:
        raise ProjectValidationError("Provide at least one run reference to adopt.")
    adopted: list[dict[str, str]] = []
    with ui.status("Adopting runs"):
        for item in run_ref:
            entry = adopt_run_into_project(item, project=project)
            adopted.append({"instance_id": entry["instance_id"], "path": entry["path"]})
    ui.print_runs(
        [
            {"instance_id": item["instance_id"], "id": "adopted", "path": item["path"]}
            for item in adopted
        ]
    )


@project_group.group("author")
def project_author_group() -> None:
    """Manage author metadata stored in an existing project's project.yaml."""


@project_author_group.command("set")
@click.option("--name", "author_name", metavar="NAME", help="Project author name.")
@click.option("--email", "author_email", metavar="EMAIL", help="Project author email.")
@click.option("--organization", metavar="ORG", help="Project author organization.")
@click.option(
    "--project",
    type=click.Path(path_type=str, dir_okay=True, file_okay=True),
    help="Project directory or project.yaml path. Defaults to the current directory.",
    show_default=False,
)
@handle_linkar_errors
def project_author_set_command(
    author_name: str | None,
    author_email: str | None,
    organization: str | None,
    project: str | None,
    ui: CliUI,
) -> None:
    """Update the top-level author metadata in project.yaml for an existing project."""
    ui.print_metadata(
        {
            "author": set_project_author(
                name=author_name,
                email=author_email,
                organization=organization,
                project=project,
            )
        }
    )


@project_author_group.command("show")
@click.option(
    "--project",
    type=click.Path(path_type=str, dir_okay=True, file_okay=True),
    help="Project directory or project.yaml path. Defaults to the current directory.",
    show_default=False,
)
@handle_linkar_errors
def project_author_show_command(project: str | None, ui: CliUI) -> None:
    """Show author metadata stored in an existing project's project.yaml."""
    ui.print_metadata({"author": get_project_author(project=project)})


@project_author_group.command("clear")
@click.option(
    "--project",
    type=click.Path(path_type=str, dir_okay=True, file_okay=True),
    help="Project directory or project.yaml path. Defaults to the current directory.",
    show_default=False,
)
@handle_linkar_errors
def project_author_clear_command(project: str | None, ui: CliUI) -> None:
    """Remove author metadata from an existing project's project.yaml."""
    clear_project_author(project=project)
    ui.print_summary_panel(
        "[accent]Project Author Cleared[/accent]",
        [("Status", "project author cleared")],
        plain_text="project author cleared",
    )


@project_group.command("remove-run")
@click.argument("run_ref")
@click.option(
    "--delete-files/--keep-files",
    default=False,
    show_default=True,
    help="Also delete the recorded run directory from disk.",
)
@click.option(
    "--project",
    type=click.Path(path_type=str, dir_okay=True, file_okay=True),
    help="Project directory or project.yaml path. Defaults to the current directory.",
    show_default=False,
)
@handle_linkar_errors
def project_remove_run_command(
    run_ref: str,
    delete_files: bool,
    project: str | None,
    ui: CliUI,
) -> None:
    """Remove a run record from the active project, optionally deleting its files."""
    result = remove_project_run(run_ref, project=project, delete_files=delete_files)
    suffix = " deleted" if delete_files else " detached"
    ui.print_run_removal(
        instance_id=result["instance_id"],
        template_id=result["id"],
        path=result["path"],
        deleted=delete_files,
        plain_text=f"{result['instance_id']}\t{result['id']}\t{result['path']}{suffix}",
    )


@project_group.command("prune")
@click.option(
    "--delete-files/--keep-files",
    default=True,
    show_default=True,
    help="Delete orphaned recorded run directories for pruned entries.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Show what would be pruned without changing project.yaml or deleting files.",
)
@click.option(
    "--template",
    "template_id",
    help="Only prune duplicate-path history for the selected template id.",
)
@click.option(
    "--keep",
    "keep_count",
    type=click.IntRange(min=1),
    default=1,
    show_default=True,
    help="Keep the newest N runs per visible path instead of only the newest one.",
)
@click.option(
    "--project",
    type=click.Path(path_type=str, dir_okay=True, file_okay=True),
    help="Project directory or project.yaml path. Defaults to the current directory.",
    show_default=False,
)
@handle_linkar_errors
def project_prune_command(
    delete_files: bool,
    dry_run: bool,
    template_id: str | None,
    keep_count: int,
    project: str | None,
    ui: CliUI,
) -> None:
    """Prune older duplicate run records, keeping the newest entry per visible path."""
    result = prune_project_runs(
        project=project,
        delete_files=delete_files,
        dry_run=dry_run,
        template_id=template_id,
        keep_count=keep_count,
    )
    removed_runs = result.get("removed_runs") if isinstance(result.get("removed_runs"), list) else []
    deleted_paths = result.get("deleted_paths") if isinstance(result.get("deleted_paths"), list) else []
    skipped_paths = result.get("skipped_paths") if isinstance(result.get("skipped_paths"), list) else []
    missing_paths = result.get("missing_paths") if isinstance(result.get("missing_paths"), list) else []
    removed_ids = ", ".join(
        str(item.get("instance_id"))
        for item in removed_runs
        if isinstance(item, dict) and item.get("instance_id")
    )
    mode_label = "dry-run" if dry_run else "applied"
    title = "[accent]Project Prune Preview[/accent]" if dry_run else "[accent]Project Pruned[/accent]"
    ui.print_summary_panel(
        title,
        [
            ("Mode", mode_label),
            ("Template", template_id or "all"),
            ("Keep newest", str(keep_count)),
            ("Removed runs", str(len(removed_runs))),
            ("Deleted dirs", str(len(deleted_paths))),
            ("Skipped dirs", str(len(skipped_paths))),
            ("Missing dirs", str(len(missing_paths))),
            ("Runs", removed_ids or "-"),
        ],
        plain_text=(
            f"{mode_label}\tremoved={len(removed_runs)}\tdeleted={len(deleted_paths)}"
            f"\tskipped={len(skipped_paths)}\tmissing={len(missing_paths)}\t"
            f"template={template_id or 'all'}\tkeep={keep_count}\t"
            f"runs={removed_ids or '-'}"
        ),
    )


@project_group.command("runs")
@click.option(
    "--project",
    type=click.Path(path_type=str, dir_okay=True, file_okay=True),
    help="Project directory or project.yaml path. Defaults to the current directory.",
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["rich", "json", "yaml"]),
    default="rich",
    show_default=True,
    help="Output format.",
)
@handle_linkar_errors
def project_runs(project: str | None, output_format: str, ui: CliUI) -> None:
    """Show template instances recorded in project.yaml."""
    runs = list_project_runs(project=project)
    if output_format == "rich":
        ui.print_runs(runs)
        return
    ui.print_data(runs, format=output_format)


@project_group.command("latest")
@click.argument("run_ref")
@click.option(
    "--project",
    type=click.Path(path_type=str, dir_okay=True, file_okay=True),
    help="Project directory or project.yaml path. Defaults to the current directory.",
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["rich", "json", "yaml"]),
    default="rich",
    show_default=True,
    help="Output format.",
)
@handle_linkar_errors
def project_latest_command(run_ref: str, project: str | None, output_format: str, ui: CliUI) -> None:
    """Show the newest matching run for a template id, run path, instance id, or meta path."""
    run_entry = latest_project_run(run_ref, project=project)
    if output_format == "rich":
        ui.print_runs([run_entry])
        return
    ui.print_data(run_entry, format=output_format)


@project_group.command("view")
@click.argument("run_ref", required=False)
@click.option(
    "--project",
    type=click.Path(path_type=str, dir_okay=True, file_okay=True),
    help="Project directory or project.yaml path. Defaults to the current directory.",
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["rich", "json", "yaml"]),
    default="rich",
    show_default=True,
    help="Output format.",
)
@handle_linkar_errors
def project_view_command(run_ref: str | None, project: str | None, output_format: str, ui: CliUI) -> None:
    """Show project metadata and recorded runs in a human-friendly view."""
    project_obj = load_project_or_discover(project)
    if project_obj is None:
        raise missing_project_error("Viewing project metadata")
    runs = list_project_runs(project=project_obj) if not run_ref else select_project_runs(run_ref, project=project_obj)
    if output_format == "rich":
        ui.print_project_view(project_obj.data, project_path=project_obj.root, runs=runs)
        return
    payload = dict(project_obj.data)
    payload["project_path"] = str(project_obj.root)
    payload["templates"] = runs
    ui.print_data(payload, format=output_format)


@app.group(
    "run",
    cls=DynamicRunGroup,
    invoke_without_command=True,
    no_args_is_help=False,
)
@click.pass_context
def run_group(ctx: click.Context) -> None:
    """Run templates. Render-mode templates reuse the visible project bundle unless you pass --refresh."""
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())
        ctx.exit(0)


run_group.add_command(raw_run_command)


@app.group(
    "render",
    cls=DynamicRenderGroup,
    invoke_without_command=True,
    no_args_is_help=False,
)
@click.pass_context
def render_group(ctx: click.Context) -> None:
    """Render template bundles without executing them. Use collect after manual execution if outputs changed."""
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())
        ctx.exit(0)


render_group.add_command(render_raw_command)


@app.command("templates")
@click.option(
    "--pack",
    multiple=True,
    type=str,
    shell_complete=shell_complete_filesystem_ref,
    help="Pack path or asset reference to include in the search. Repeat to add more than one.",
    show_default=False,
)
@click.option(
    "--project",
    type=click.Path(path_type=str, dir_okay=True, file_okay=True),
    help="Project directory or project.yaml path. Defaults to the current directory.",
    show_default=False,
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["rich", "json", "yaml"]),
    default="rich",
    show_default=True,
    help="Output format.",
)
@handle_linkar_errors
def templates_command(pack: tuple[str, ...], project: str | None, output_format: str, ui: CliUI) -> None:
    """List templates visible from explicit packs and the active project configuration."""
    templates = list_templates(pack_refs=list(pack), project=project)
    if output_format == "rich":
        ui.print_templates(templates)
        return
    ui.print_data(templates, format=output_format)


@app.command("collect")
@click.argument("run_ref")
@click.option(
    "--project",
    type=click.Path(path_type=str, dir_okay=True, file_okay=True),
    help="Project directory or project.yaml path. Defaults to the current directory.",
    show_default=False,
)
@click.option(
    "--state",
    type=click.Choice(["rendered", "completed", "failed"]),
    default="completed",
    show_default=True,
    help="State recorded after collecting a manually executed run.",
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["rich", "json", "yaml"]),
    default="rich",
    show_default=True,
    help="Output format.",
)
@handle_linkar_errors
def collect_command(
    run_ref: str,
    project: str | None,
    state: str,
    output_format: str,
    ui: CliUI,
) -> None:
    """Collect outputs after manual execution and update the recorded run state."""
    with ui.status("Collecting outputs"):
        result = collect_run_outputs(run_ref, project=project, state=state)
    if output_format == "rich":
        ui.print_collect_completed(result)
        return
    ui.print_data(result, format=output_format)


@app.command("test")
@click.argument("template", shell_complete=shell_complete_template_ref)
@click.option(
    "--pack",
    multiple=True,
    type=str,
    shell_complete=shell_complete_filesystem_ref,
    help="Pack path or asset reference to search for the template. Repeat to add more than one.",
    show_default=False,
)
@click.option(
    "--project",
    type=click.Path(path_type=str, dir_okay=True, file_okay=True),
    help="Project directory or project.yaml path. Defaults to the current directory.",
    show_default=False,
)
@click.option(
    "--outdir",
    type=click.Path(path_type=str, dir_okay=True, file_okay=True),
    help="Write test artifacts to a specific directory instead of the default test workspace.",
    show_default=False,
)
@click.option(
    "--verbose",
    is_flag=True,
    help="Stream the template test stdout and stderr while it runs.",
    show_default=False,
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["rich", "json", "yaml"]),
    default="rich",
    show_default=True,
    help="Output format.",
)
@handle_linkar_errors
def test_command(
    template: str,
    pack: tuple[str, ...],
    project: str | None,
    outdir: str | None,
    verbose: bool,
    output_format: str,
    ui: CliUI,
) -> None:
    """Run a template-local test.sh or test.py if the template provides one."""
    if verbose:
        result = test_template(
            template,
            project=project,
            outdir=outdir,
            pack_refs=list(pack),
            verbose=True,
        )
    else:
        with ui.status("Testing template"):
            result = test_template(
                template,
                project=project,
                outdir=outdir,
                pack_refs=list(pack),
            )
    if output_format == "rich":
        ui.print_test_completed(result)
        return
    ui.print_data(result, format=output_format)


@app.group("inspect")
def inspect_group() -> None:
    """Inspect metadata for recorded Linkar runs."""


@inspect_group.command("run")
@click.argument("run_ref")
@click.option(
    "--project",
    type=click.Path(path_type=str, dir_okay=True, file_okay=True),
    help="Project directory or project.yaml path. Defaults to the current directory.",
    show_default=False,
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["rich", "json", "yaml"]),
    default="rich",
    show_default=True,
    help="Output format.",
)
@handle_linkar_errors
def inspect_run_command(run_ref: str, project: str | None, output_format: str, ui: CliUI) -> None:
    """Inspect run metadata by instance id, unique template id, run path, or meta path."""
    metadata = inspect_run(run_ref, project=project)
    if output_format == "rich":
        ui.print_metadata(metadata)
        return
    ui.print_data(metadata, format=output_format)


@app.command("serve")
@click.option("--host", default="127.0.0.1", metavar="HOST", show_default=True, help="Host interface to bind.")
@click.option("--port", default=8000, type=int, metavar="PORT", show_default=True, help="Port to listen on.")
@click.option(
    "--api-token",
    "api_tokens",
    multiple=True,
    metavar="TOKEN[:ROLES]",
    help="Bearer token spec for the local API. Repeat as needed. Roles default to read,resolve,execute.",
)
def serve_command(host: str, port: int, api_tokens: tuple[str, ...]) -> None:
    """Expose the local project/runtime API over HTTP for automation and agents."""
    ui = CliUI()
    parsed_api_tokens = parse_api_token_specs(list(api_tokens)) or None
    ui.print_server_banner(host, port, auth_enabled=parsed_api_tokens is not None)
    serve(host=host, port=port, api_tokens=parsed_api_tokens)


def main() -> int:
    import sys
    from linkar.updates.notice import maybe_notice
    try:
        app.main(prog_name="linkar")
    finally:
        maybe_notice(sys.argv[1:])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
