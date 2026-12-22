# Linkar

**Turn a shared script into a working directory your team can inspect, edit and run.**

Linkar is a local CLI for reusable analysis scripts. It fills in parameters, connects
files from earlier runs and records what each step used. You choose which step to
run next. The scripts, settings and results stay on disk.

[Quickstart](https://chaochungkuo.github.io/linkar/tutorials/getting-started/) · [Examples](examples/packs) · [CLI reference](https://chaochungkuo.github.io/linkar/explanations/cli-reference/) · [API and MCP](https://chaochungkuo.github.io/linkar/explanations/interfaces-and-automation/)

## See what Linkar saves you

Imagine a colleague ran an analysis yesterday. You need its results for a report.
Which directory did they use? Which settings should you change? Can you check the
command before it runs?

Here is the same handoff in a tiny text example. The first script writes a message.
The second reads it. **You never type the path between them.**

```bash
linkar run produce_message --message "Batch 42 ready"
linkar render consume_message --binding default
```

The second command prepares a folder and stops. Open the launcher, change the
script if needed, then run it from inside the folder.

```text
demo/
├── project.yaml                    # Pack, parameters and recorded runs
├── produce_message/
│   └── results/message.txt         # Batch 42 ready
├── consume_message/
│   ├── run.sh                      # Resolved input path and launch command
│   ├── script.sh                   # The script you can review or edit
│   └── results/                    # Output goes here
└── .linkar/                        # Run metadata, history and diagnostics
```

## Try it locally

Use a fresh directory with Git, Bash, Python 3.9+ and pipx. The clone supplies
the example pack. The demo needs no sample data, server or API key.

```bash
pipx install git+https://github.com/chaochungkuo/linkar.git
git clone --depth 1 https://github.com/chaochungkuo/linkar.git linkar-examples
linkar project init --name demo
cd demo
linkar pack add ../linkar-examples/examples/packs/chaining --id demo
linkar run produce_message --message "Batch 42 ready"
linkar render consume_message --binding default
cat consume_message/run.sh
```

Find the `export RESULTS_DIR=` line. The [pack's binding](examples/packs/chaining/linkar_pack.yaml)
points it at the output of `produce_message`. Run the reviewed script and check its result.

```bash
(cd consume_message && bash run.sh) && cat consume_message/results/consumed.txt
```

Expected output

```text
consumed: Batch 42 ready
```

Once you verify the result, record the manual run and inspect the source of its input.

```bash
linkar collect ./consume_message
linkar inspect run consume_message --format json
```

Look for `param_provenance.results_dir`. It names the producing template and output.
If the command failed, use `linkar collect ./consume_message --state failed` instead.
The [full walkthrough](website/src/content/tutorials/getting-started.md) shows how
to try a second input without overwriting the first workspace.

## Where it helps

| When you need to… | Use | What you get |
| --- | --- | --- |
| Review settings before a long job | `linkar render TEMPLATE` | An editable directory with a launcher |
| Execute a familiar task | `linkar run TEMPLATE` | Results and an execution record |
| Bring earlier work into a new project | `linkar project init --name study --adopt PATH` | A reference to an existing Linkar run |
| Track a manual run | `linkar collect PATH` | Updated outputs and recorded state |
| Check a handoff | `linkar status` (0.12+) | Recorded states and missing paths |
| Understand a result | `linkar inspect run RUN_REF` | Parameters, sources and output paths |

### A sequencing facility example

A sequencing run can serve several research groups. With a facility pack configured,
an analyst can select one group's processed output, prepare an analysis and review
the sample sheet before starting the expensive step.

```bash
linkar project init --name study --adopt /data/fastq/RUN/results/output/STUDY
cd study
linkar render nfcore_3mrnaseq --agendo-id REQUEST_ID
cd nfcore_3mrnaseq
cat samplesheet.csv
cat run.sh
```

These names come from [IZKF Pack](https://github.com/IZKF-Genomics/izkf_pack).
Replace the paths and request ID with your own. The pack supplies the facility
lookups and analysis tools. Linkar handles the project and run records.

## Bring your own scripts

A **template** wraps one task. A **pack** groups templates and can say how one
task finds another's outputs. A **project** records the work you actually ran.

Start with [a single command](examples/packs/basic/templates/simple_echo) or
[a shell script](examples/packs/chaining/templates/produce_message). Keep the
tools you already use. Template dependencies must be available where you run them.
Review unfamiliar packs before use, since bindings and render hooks can execute code.

- [Write a template](website/src/content/tutorials/authoring-script-sh.md)
- [Publish and update a Git-backed pack](website/src/content/tutorials/managing-git-backed-packs.md)
- [Understand projects, history and cleanup](website/src/content/explanations/project-lifecycle.md)

## Automate the same work

Scripts can read structured JSON. Agents can inspect a template, resolve inputs and
render a workspace through the local HTTP API or MCP. **Resolution can contact
external services.** Review the template's effects before submitting a job.

| Interface | Start here |
| --- | --- |
| CLI | `linkar project runs --format json` |
| Local HTTP | `linkar serve` then `GET /v1/schema` |
| MCP | Install the [MCP extra](website/src/content/tutorials/using-linkar-from-agents.md) and run `linkar mcp serve` |
| Supervised execution | [Machine protocol for fixed inputs](docs/dev/machine-execution.md) |

In 0.12, [project automation](docs/dev/project-automation.md) adds batch adoption,
status and optional directory discovery. The machine runner has a narrower contract
and rejects render hooks. Use the CLI, HTTP or MCP for pack-driven preparation.

## Maintain or contribute

- Check [update behavior](docs/dev/updates.md) and [update notices](docs/dev/update-notices.md) before upgrading a shared installation.
- Run the engine tests from the repository root with `pixi run test`.
- Build the [Astro documentation](website/) with Node 22 using `cd website && npm ci && npm run build`.
