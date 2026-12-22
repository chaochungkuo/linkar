---
title: Pass a result between two scripts
description: Run one script, review the next one and trace the file that connects them. The example uses a single line of text.
order: 1
status: ready
---

## Install Linkar

Use a fresh directory on Linux or macOS with Git, Bash and Python 3.9 or later.
Choose one installer.

```bash
pipx install git+https://github.com/chaochungkuo/linkar.git
```

If you use uv, run this instead.

```bash
uv tool install git+https://github.com/chaochungkuo/linkar.git
```

Check the installation with `linkar --version`. The two-script demo works on
0.11 and 0.12. You can run it without a server or a facility account.

## Create a local project

The CLI installation gives you the command. Clone the repository to get the
example scripts and their pack configuration.

```bash
git clone --depth 1 https://github.com/chaochungkuo/linkar.git linkar-examples
linkar project init --name demo
cd demo
linkar pack add ../linkar-examples/examples/packs/chaining --id demo
```

Open `project.yaml`. The pack is registered for this project. A teammate can
use a different pack in another directory without changing your defaults.

## Write the first file

```bash
linkar run produce_message --message "Batch 42 ready"
cat produce_message/results/message.txt
```

You should see `Batch 42 ready`. The producer writes a line of text, and Linkar
records its results directory. In your own project this could be a directory
of tables needed by a report.

## Prepare the second script

```bash
linkar render consume_message --binding default
cat consume_message/run.sh
cat consume_message/script.sh
```

Look for `export RESULTS_DIR=` in the launcher. Its value ends in
`produce_message_001/results` on a fresh project. The script reads
`message.txt` from that directory. Nothing has run in the second folder yet.

How did it find the file? The pack author wrote this rule once in
[`linkar_pack.yaml`](https://github.com/chaochungkuo/linkar/blob/main/examples/packs/chaining/linkar_pack.yaml).

```yaml
templates:
  consume_message:
    params:
      results_dir:
        template: produce_message
        output: results_dir
```

The consumer asks for `results_dir`. The rule names the producer and its output.
You chose when to run the producer. Rendering the consumer does not start it again.

## Run and record the result

Run the launcher from the directory it belongs to. Parentheses keep your
terminal in the project root after the command finishes.

```bash
(cd consume_message && bash run.sh) && cat consume_message/results/consumed.txt
```

Expected output

```text
consumed: Batch 42 ready
```

After checking the result, record the successful manual run.

```bash
linkar collect ./consume_message
linkar inspect run consume_message --format json
```

If execution failed, use `linkar collect ./consume_message --state failed`
instead. Collection records the state you supply and defaults to completed.

In the JSON, find this part of the record.

```json
{
  "param_provenance": {
    "results_dir": {
      "binding_source": "output",
      "output": "results_dir",
      "source": "binding",
      "template": "produce_message"
    }
  }
}
```

This answers a question a directory listing alone cannot answer. Who chose the
input? Here the pack's rule selected a recorded output. On Linkar 0.12 or later,
run `linkar status` for a quick check of both records and their paths.

## Try a second batch

Stay in `demo`. Give the second consumer its own directory to preserve the
reviewed launcher and result from the first batch.

```bash
linkar run produce_message --message "Batch 43 ready"
linkar render consume_message --binding default --outdir ./batch43
(cd batch43 && bash run.sh) && cat batch43/results/consumed.txt
```

You should now see `consumed: Batch 43 ready`. Check the first result again with
`cat consume_message/results/consumed.txt`. It still says `Batch 42 ready`.
After verifying the new result, run `linkar collect ./batch43`. Use the directory
path to inspect a specific run when more than one has the same template ID.

## Apply it to your project

- To wrap an existing script, follow [the shell template tutorial](../authoring-script-sh/).
- To reuse a team's pack, see [pack scope and configuration](../packs-and-scope/).
- To start from an existing Linkar run, use `linkar project init --name study --adopt /path/to/run` from the directory where you want to create the project.
- To use an agent, follow [the automation tutorial](../using-linkar-from-agents/).
