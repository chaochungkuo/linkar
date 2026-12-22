---
title: Why use Linkar?
description: A shared analysis script is only part of a handoff. Your colleague also needs the right inputs, the settings you chose and a way to check the result.
order: 1
---

## A report is due again next month

Your team has a script that makes a report from a directory of tables. Last
month someone copied the script, changed three paths and ran it on the cluster.
This month you need a similar report for two new batches.

With Linkar, the author describes the script once. Each analyst can then prepare
a separate directory for each batch, review the inputs and run the script with
the tools they already use.

| Question | Where to look |
| --- | --- |
| What can I change? | The template's declared parameters and the rendered configuration files |
| Which command will run? | The generated `run.sh` and any scripts it calls |
| Which tables will it read? | The resolved paths in the launcher and the parameter sources in `linkar inspect run` |
| What did the project record? | `project.yaml` and the run metadata in `.linkar/` |
| Are the recorded folders still there? | `linkar status` in 0.12 or later |

## Put the shared decision in the pack

A **template** wraps one job, such as generating tables or building the report.
A **pack** distributes related templates. Its author can add a **binding** to
say that the report's input should come from the table generator's recorded
output. An analyst can still pass a different input explicitly.

The [two-script quickstart](../../tutorials/getting-started/) demonstrates this
with one line of text. The same rule works for a directory containing thousands
of files. The binding selects a path. You decide when to run each job.

## Keep the review step

Use `linkar render` when someone needs to check settings before committing hours
of compute time. The analyst can edit local configuration, submit the launcher
through an existing scheduler and collect the results once the job finishes.
Use `linkar run` when you want Linkar to execute a task directly.

The distinction matters for shared infrastructure. For example, a sequencing
facility can process one instrument run, then create a separate project for
each group using its own output directory. With the facility's pack configured,
an analyst might use the following commands.

```bash
linkar project init --name study --adopt /data/fastq/RUN/results/output/STUDY
cd study
linkar render nfcore_3mrnaseq --agendo-id REQUEST_ID
```

The [IZKF Pack](https://github.com/IZKF-Genomics/izkf_pack) supplies those
facility-specific settings and lookups. The analyst can check the sample sheet
before launching Nextflow. A new project can adopt the processed data without
repeating the original sequencing work.

## Know what the record proves

A project records the work you performed. A path can later change, a manual edit
can affect the result and an external job can fail. Check the actual outputs
before recording success. For important small inputs, a template author can
request [a staged copy](../params-bindings-and-resolution/) with a checksum.
For a handoff, keep the required data, tool versions and environment alongside
the [project history](../project-runs-and-metadata/).

If one command already meets your needs, run it directly. Linkar earns its place
when you keep repeating the setup or explaining it to another person. Your
existing pipeline or scheduler still handles dependencies and compute resources.
