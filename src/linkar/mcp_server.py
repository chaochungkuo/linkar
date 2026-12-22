from __future__ import annotations

from typing import Any

from linkar.runtime.discovery import discover
from linkar.runtime.project_operations import change_project, project_status
from linkar.mcp_tools import (
    collect_run_outputs_tool,
    describe_template_tool,
    get_run_outputs_tool,
    get_run_runtime_tool,
    inspect_run_tool,
    latest_project_run_tool,
    list_project_assets_tool,
    list_project_runs_tool,
    list_templates_tool,
    render_template_tool,
    resolve_template_tool,
    run_template_tool,
    test_template_tool,
)


def _require_mcp() -> Any:
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:  # pragma: no cover - exercised through CLI/runtime use
        raise RuntimeError(
            "MCP support requires the optional dependency 'mcp'. Install it with "
            "`pipx install --force 'linkar[mcp] @ git+https://github.com/chaochungkuo/linkar.git'`, "
            "or add the 'mcp' extra to the environment containing Linkar."
        ) from exc
    return FastMCP


def build_server() -> Any:
    FastMCP = _require_mcp()
    mcp = FastMCP("Linkar")

    @mcp.tool(description="List configured sources or find recent matching directories. Omit source to check availability.")
    def linkar_discover(source: str | None = None, query: str = "", limit: int = 20) -> dict[str, Any]:
        return discover(source, query, limit)

    @mcp.tool(description="Create a named project under parent. Optionally adopt existing run directories.")
    def linkar_create_project(parent: str, name: str, adopt: list[str] | None = None) -> dict[str, Any]:
        return change_project({"parent": parent, "name": name, "adopt": adopt or []}, create=True)

    @mcp.tool(description="Import existing run paths into a project without modifying source metadata.")
    def linkar_adopt_run(project: str, adopt: list[str]) -> dict[str, Any]:
        return change_project({"project": project, "adopt": adopt}, create=False)

    @mcp.tool(description="List recorded project states and check workspace and metadata availability.")
    def linkar_project_status(project: str | None = None) -> dict[str, Any]:
        return project_status(project)

    @mcp.tool(description="List templates available from explicit pack refs, the current project, and global config.")
    def linkar_list_templates(
        project: str | None = None,
        pack_refs: list[str] | None = None,
    ) -> dict[str, Any]:
        return list_templates_tool(project=project, pack_refs=pack_refs)

    @mcp.tool(description="Describe one template contract, including params, outputs, and runtime entrypoint.")
    def linkar_describe_template(
        template: str,
        project: str | None = None,
        pack_refs: list[str] | None = None,
    ) -> dict[str, Any]:
        return describe_template_tool(template=template, project=project, pack_refs=pack_refs)

    @mcp.tool(description="Resolve a template's params through explicit values, bindings, project outputs, and defaults without executing it.")
    def linkar_resolve(
        template: str,
        params: dict[str, Any] | None = None,
        project: str | None = None,
        pack_refs: list[str] | None = None,
        binding_ref: str | None = None,
    ) -> dict[str, Any]:
        return resolve_template_tool(
            template=template,
            params=params,
            project=project,
            pack_refs=pack_refs,
            binding_ref=binding_ref,
        )

    @mcp.tool(description="Run a template and return the recorded run artifact paths and metadata.")
    def linkar_run(
        template: str,
        params: dict[str, Any] | None = None,
        project: str | None = None,
        outdir: str | None = None,
        pack_refs: list[str] | None = None,
        binding_ref: str | None = None,
    ) -> dict[str, Any]:
        return run_template_tool(
            template=template,
            params=params,
            project=project,
            outdir=outdir,
            pack_refs=pack_refs,
            binding_ref=binding_ref,
        )

    @mcp.tool(description="Render a template bundle and return the staged launcher and metadata paths.")
    def linkar_render(
        template: str,
        params: dict[str, Any] | None = None,
        project: str | None = None,
        outdir: str | None = None,
        pack_refs: list[str] | None = None,
        binding_ref: str | None = None,
    ) -> dict[str, Any]:
        return render_template_tool(
            template=template,
            params=params,
            project=project,
            outdir=outdir,
            pack_refs=pack_refs,
            binding_ref=binding_ref,
        )

    @mcp.tool(
        description="Collect declared outputs and record the run as rendered, completed, or failed."
    )
    def linkar_collect(
        run_ref: str,
        project: str | None = None,
        state: str = "completed",
    ) -> dict[str, Any]:
        return collect_run_outputs_tool(run_ref=run_ref, project=project, state=state)

    @mcp.tool(description="Run a template's local test entrypoint through Linkar.")
    def linkar_test(
        template: str,
        project: str | None = None,
        outdir: str | None = None,
        pack_refs: list[str] | None = None,
    ) -> dict[str, Any]:
        return test_template_tool(
            template=template,
            project=project,
            outdir=outdir,
            pack_refs=pack_refs,
        )

    @mcp.tool(description="List recorded runs from the current or selected project.")
    def linkar_list_project_runs(project: str | None = None) -> dict[str, Any]:
        return list_project_runs_tool(project=project)

    @mcp.tool(description="Return the newest matching recorded run for a template id, run path, instance id, or meta path.")
    def linkar_get_latest_project_run(run_ref: str, project: str | None = None) -> dict[str, Any]:
        return latest_project_run_tool(run_ref=run_ref, project=project)

    @mcp.tool(description="List packs configured on the current or selected project.")
    def linkar_list_project_assets(project: str | None = None) -> dict[str, Any]:
        return list_project_assets_tool(project=project)

    @mcp.tool(description="Inspect the full metadata for one recorded run by instance id or path.")
    def linkar_inspect_run(run_ref: str, project: str | None = None) -> dict[str, Any]:
        return inspect_run_tool(run_ref=run_ref, project=project)

    @mcp.tool(description="Read only the outputs for one recorded run.")
    def linkar_get_run_outputs(run_ref: str, project: str | None = None) -> dict[str, Any]:
        return get_run_outputs_tool(run_ref=run_ref, project=project)

    @mcp.tool(description="Read only the runtime diagnostics for one recorded run.")
    def linkar_get_run_runtime(run_ref: str, project: str | None = None) -> dict[str, Any]:
        return get_run_runtime_tool(run_ref=run_ref, project=project)

    return mcp


def main() -> None:
    server = build_server()
    server.run()


if __name__ == "__main__":
    main()
