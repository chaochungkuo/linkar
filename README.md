# Linkar

**Share an analysis script. Give every run its own editable folder.**

Linkar prepares the files for a run, fills in input paths and records the parameters
and outputs in a local project. Review the launcher before a long job, run it with
Bash, then pick up the results from the terminal, an API client or an AI agent.

[Documentation](https://chaochungkuo.github.io/linkar/) · [Example packs](examples/packs) · [CLI reference](https://chaochungkuo.github.io/linkar/explanations/cli-reference/) · [API and MCP](https://chaochungkuo.github.io/linkar/explanations/interfaces-and-automation/)

![Linkar renders a shared template and sample.fastq into an editable workspace. Running the launcher writes a summary, and collect updates the project.](website/src/assets/linkar-run.svg)

## Try a real script with two test reads

The bundled [fastq_stats script](examples/packs/basic/templates/fastq_stats/script.sh)
counts records in a tiny FASTQ fixture with four lines per read. It uses Bash and awk. The
example runs locally without a service, API key or research dataset.

### 1. Set up a project

Follow the [illustrated example](https://chaochungkuo.github.io/linkar/) or use a fresh directory with Git, Python 3.9+ and pipx. The clone supplies the
templates and sample file. If you already have Linkar, skip the install line.

```bash
pipx install git+https://github.com/chaochungkuo/linkar.git
git clone --depth 1 https://github.com/chaochungkuo/linkar.git
linkar project init --name study
cd study
linkar pack add ../linkar/examples/packs/basic --id basic
cp ../linkar/examples/packs/basic/templates/fastq_stats/testdata/sample.fastq .
```

### 2. Review the command before running it

```bash
linkar render fastq_stats --input-fastq ./sample.fastq --sample-name pilot
cat fastq_stats/run.sh
```

The launcher contains the resolved path, sample name and command.
For a project under `/work/study`, the last lines look like this.

```bash
export INPUT_FASTQ=/work/study/sample.fastq
export SAMPLE_NAME=pilot
exec "./script.sh"
```

### 3. Run it and check the result

```bash
(cd fastq_stats && bash run.sh) && cat fastq_stats/results/summary.txt
```

```text
sample=pilot
reads=2
```

After verifying the output, record the successful manual run.

```bash
linkar collect ./fastq_stats
linkar inspect run fastq_stats --format json
```

If the script failed, use `linkar collect ./fastq_stats --state failed` instead.
Collection records the state you supply. It defaults to completed.

## What changes on the next project?

Your team registers the same **pack** of scripts. Each **template** describes
one task and its inputs. The **project** records which runs and outputs belong
together. You can keep a separate workspace for each batch with `--outdir`.

| What you need | What to use |
| --- | --- |
| Review configuration before starting a job | `linkar render TEMPLATE` |
| Execute a familiar task directly | `linkar run TEMPLATE` |
| Bring existing Linkar results into a new study | `linkar project init --name study --adopt PATH` |
| Check recorded states and missing paths | `linkar status` |
| Find out which inputs a run used | `linkar inspect run RUN_REF` |

### Pass a file between scripts

A pack can also tell the next script where to find an earlier result.
This rule from the [chaining example](examples/packs/chaining/linkar_pack.yaml)
selects the result directory for the second script.

```mermaid
flowchart LR
  A["produce_message"] -->|writes| B["results/message.txt"]
  B -->|results_dir binding| C["consume_message"]
  C -->|writes| D["results/consumed.txt"]
```

You choose when each step runs. The binding saves you from looking up and
retyping a path. [Try the two-script walkthrough](website/src/content/tutorials/getting-started.md)
to see the recorded input source and repeat the handoff with another batch.

### Use a facility pack

A sequencing facility can process one run for several groups. An analyst can adopt
a single group's output and prepare a downstream analysis without repeating the
original work. With [IZKF Pack](https://github.com/IZKF-Genomics/izkf_pack)
configured, replace the example names and paths with your own.

```bash
linkar project init --name study --adopt /data/fastq/RUN/results/output/STUDY
cd study
linkar render nfcore_3mrnaseq --agendo-id REQUEST_ID
cat nfcore_3mrnaseq/samplesheet.csv
```

The pack supplies the facility lookups. The analyst reviews the sample sheet
before launching Nextflow. Review unfamiliar packs before use, since bindings
and render hooks can execute code.

## Bring your own tools

- **Script authors** can [wrap a shell script](website/src/content/tutorials/authoring-script-sh.md) or start with [one command](examples/packs/basic/templates/simple_echo).
- **Teams** can [share a Git-backed pack](website/src/content/tutorials/managing-git-backed-packs.md) and [manage project history](website/src/content/explanations/project-lifecycle.md).
- **Automation clients** can read `linkar status --format json`, start `linkar serve` and inspect `GET /v1/schema`, or [install the MCP extra](website/src/content/tutorials/using-linkar-from-agents.md) and run `linkar mcp serve`.

See [project automation](docs/dev/project-automation.md) for directory discovery
and batch adoption. The [supervised machine runner](docs/dev/machine-execution.md)
requires fixed inputs and rejects render hooks. Use the CLI, HTTP or MCP for
pack-driven preparation.

## Maintain or contribute

- Check [update behavior](docs/dev/updates.md) and [update notices](docs/dev/update-notices.md) before upgrading a shared installation.
- Run the engine tests from the repository root with `pixi run test`.
- Build the [Astro documentation](website/) with Node 22 using `cd website && npm ci && npm run build`.
