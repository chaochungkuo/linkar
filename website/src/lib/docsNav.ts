export type DocsNavItem = {
  title: string;
  href: string;
  description?: string;
};

export type DocsNavGroup = {
  title: string;
  description: string;
  items: DocsNavItem[];
};

export const docsNav: DocsNavGroup[] = [
  {
    title: "Start",
    description: "Understand the model, install Linkar, configure packs, and run the first template.",
    items: [
      {
        title: "Why Linkar",
        href: "explanations/why-linkar/",
        description: "See how a team shares scripts, reviews settings and traces a result.",
      },
      {
        title: "First run",
        href: "tutorials/first-run/",
        description: "Inspect a launcher and check a report with two test reads.",
      },
      {
        title: "Connect two scripts",
        href: "tutorials/getting-started/",
        description: "Pass a file between two scripts and repeat the handoff with another input.",
      },
      {
        title: "Packs and scope",
        href: "tutorials/packs-and-scope/",
        description: "Understand global packs, project packs, and explicit pack references.",
      },
      {
        title: "Git-backed packs",
        href: "tutorials/managing-git-backed-packs/",
        description: "Update remote packs and switch between local and GitHub-backed sources.",
      },
    ],
  },
  {
    title: "Projects",
    description: "Understand project state, runs, metadata, cleanup, and reproducibility.",
    items: [
      {
        title: "Project lifecycle",
        href: "explanations/project-lifecycle/",
        description: "Render, run, collect, clean, inspect, and prune in context.",
      },
      {
        title: "Project runs and metadata",
        href: "explanations/project-runs-and-metadata/",
        description: "What lives in `project.yaml` and under `.linkar/`.",
      },
      {
        title: "Pack and project model",
        href: "explanations/pack-and-project-model/",
        description: "Why reusable assets and local work live in separate places.",
      },
      {
        title: "Reproducibility and versioning",
        href: "explanations/reproducibility-and-versioning/",
        description: "Pack revisions, run metadata, and update policy.",
      },
    ],
  },
  {
    title: "Templates",
    description: "Write template contracts, resolve params, test locally, and wrap external tools.",
    items: [
      {
        title: "Template runtime contract",
        href: "explanations/template-runtime-contract/",
        description: "The `linkar_template.yaml` contract and render/run behavior.",
      },
      {
        title: "Params, bindings, and resolution",
        href: "explanations/params-bindings-and-resolution/",
        description: "How explicit params, defaults, and pack bindings interact.",
      },
      {
        title: "Authoring script.sh templates",
        href: "tutorials/authoring-script-sh/",
        description: "Use shell entrypoints when local orchestration is still simple.",
      },
      {
        title: "Python entrypoints",
        href: "tutorials/python-entry-and-runtime-metadata/",
        description: "Move complex template logic into Python while keeping run scripts small.",
      },
      {
        title: "Testing templates",
        href: "tutorials/testing-basic-templates/",
        description: "Test template behavior and output contracts locally.",
      },
      {
        title: "Wrapping external pipelines",
        href: "tutorials/wrapping-external-pipelines/",
        description: "Turn external CLI workflows into inspectable Linkar templates.",
      },
      {
        title: "Build a real pack",
        href: "tutorials/build-a-real-pack/",
        description: "Create a useful pack with templates and bindings.",
      },
    ],
  },
  {
    title: "Automation",
    description: "Use Linkar from local services, agents, and site-specific discovery layers.",
    items: [
      {
        title: "CLI, API, and MCP interfaces",
        href: "explanations/interfaces-and-automation/",
        description: "The shared runtime semantics across human and machine interfaces.",
      },
      {
        title: "Local API reference",
        href: "explanations/local-api-reference/",
        description: "HTTP endpoints and response conventions.",
      },
      {
        title: "Using Linkar from agents",
        href: "tutorials/using-linkar-from-agents/",
        description: "Use the CLI, API, and MCP server from automation clients.",
      },
      {
        title: "Discovery layers and site packs",
        href: "explanations/discovery-layers-and-site-packs/",
        description: "How site-specific lookup logic belongs in packs.",
      },
    ],
  },
  {
    title: "Reference",
    description: "Lookup material for commands, API surfaces, examples, and advanced details.",
    items: [
      {
        title: "CLI reference",
        href: "explanations/cli-reference/",
        description: "Commands, subcommands, common examples, and structured output support.",
      },
      {
        title: "Example pack progression",
        href: "tutorials/example-pack-progression/",
        description: "Map bundled examples to the patterns they demonstrate.",
      },
    ],
  },
];

export function withBase(base: string, href: string): string {
  return `${base}${href}`;
}
