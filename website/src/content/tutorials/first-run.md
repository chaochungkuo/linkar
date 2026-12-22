---
title: Review a script before you run it
description: Use two test reads to see exactly what Linkar prepares, what Bash executes and what gets recorded in your project.
order: 0
status: ready
---

## Get the example

Start in a fresh directory with Git, Bash, awk, Python 3.9+ and pipx.
The example includes a small FASTQ file. You do not need a sequencing instrument,
a database or an API key. Skip the first line if Linkar is installed.

```bash
pipx install git+https://github.com/chaochungkuo/linkar.git
git clone --depth 1 https://github.com/chaochungkuo/linkar.git
linkar project init --name study
cd study
linkar pack add ../linkar/examples/packs/basic --id basic
cp ../linkar/examples/packs/basic/templates/fastq_stats/testdata/sample.fastq .
```

The clone supplies the example pack. The project keeps a reference to it
in `project.yaml`. Keep that checkout in place while you work.

## Check the input

```bash
cat sample.fastq
```

You should see two records starting with `@read1` and `@read2`. The
[example script](https://github.com/chaochungkuo/linkar/blob/main/examples/packs/basic/templates/fastq_stats/script.sh)
divides the line count by four. This makes the expected result easy to check
for this fixture. It assumes plain text with exactly four lines per read.

## Render an editable directory

```bash
linkar render fastq_stats --input-fastq ./sample.fastq --sample-name pilot
cat fastq_stats/run.sh
```

Find these three lines near the end. Your absolute path will differ.

```bash
export INPUT_FASTQ=/work/study/sample.fastq
export SAMPLE_NAME=pilot
exec "./script.sh"
```

Open `fastq_stats/script.sh` to see the counting command. Both files live in
your project, so you can review or change them without editing the shared pack.
The launcher references the input file by path. Keep the file available.

## Execute and verify

```bash
(cd fastq_stats && bash run.sh) && cat fastq_stats/results/summary.txt
```

The parentheses return you to the project root. Compare the summary with
the records you saw in the input.

```text
sample=pilot
reads=2
```

## Record the outcome

After verifying the result, run the following commands in `study`.

```bash
linkar collect ./fastq_stats
linkar inspect run fastq_stats --format json
```

Collection defaults to completed. If the script failed, record that with
`linkar collect ./fastq_stats --state failed` instead. On Linkar 0.12+,
`linkar status` shows the recorded state and flags missing workspace or metadata paths.

The JSON records the original parameters, the template ID and the results directory.
Manual changes to your script do not rewrite the recorded parameter choices.
Keep edited files with the results when you share them.

## Repeat with a different label

You have already checked the script. Now try the direct execution path in a
separate folder. Use the same input so you can predict the count.

```bash
linkar run fastq_stats --input-fastq ./sample.fastq --sample-name repeat --outdir ./repeat
cat repeat/results/summary.txt
cat fastq_stats/results/summary.txt
```

Both summaries should report two reads. One says `repeat` and the other
still says `pilot`. Direct execution uses the pack template. It does not
copy edits from the earlier `fastq_stats` workspace.

Next, [pass one script's output to another](../getting-started/) to see how
a pack can fill in paths for you. Start that example in a fresh directory.
