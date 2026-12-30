"""The default Slurm site policy, tried on DelftBlue."""

import re

from praxic.workflow.slurm import _MEMORY_REFUSAL, _PARTITION_REFUSAL, _SIZE_REFUSAL, Slurm

_SIZE_DETAILS = {
    "sbatch: error: This job submission doesn't specify the number of tasks. Specify '--ntasks=<ntasks>'.",
    "sbatch: error: This job submission doesn't specify the amount of memory per-cpu (or per-gpu). "
    "Specify '--mem-per-cpu=<mem>'.",
}


def _per_cpu(memory, cores):
    return (memory + cores - 1) // cores


def _revision_hint(request):
    reason = request.get("reason", "").lower()
    if "qos" in reason:
        return "Check --qos for this account and partition. Inspect the options with praxic submit --dry-run"
    if "memory" not in reason and "--mem" not in reason:
        return "Inspect the requested job options, including --extra, with praxic submit --dry-run"
    if request["memory"] is None:
        sizing = ("Check the Slurm memory option in --extra. "
                  "Normally Praxic divides MiB per node by CPUs per node and rounds up.")
    else:
        memory, cores = request["memory"], request["cores"]
        sizing = (f"Per node, {memory} MiB / {cores} {'CPU' if cores == 1 else 'CPUs'} "
                  f"rounded up gives {_per_cpu(memory, cores)} MiB per CPU.")
    return (f"{sizing} Check the partition limit. To resize the job, adjust praxic submit --memory or --cores. "
            "For command resources, repeat praxic template with the same name and new -r values "
            "(study.template in Python). Check the operation with praxic show OPERATION "
            "(by default TEMPLATE:FIRST_OUTPUT, for example praxic show solve:solve). "
            "See 'Revising a memory request' in praxic guide")


class Adapter(Slurm):
    hint = staticmethod(_revision_hint)

    def resources(self, size, extra):
        supplied = {flag.partition("=")[0] for flag in extra}
        options = [] if supplied.intersection({"--ntasks", "-n"}) else [f"--ntasks={size['nodes']}"]
        if size["memory"]:
            options.append(f"--mem-per-cpu={_per_cpu(size['memory'], size['cores'])}M")
        return options

    def details(self, messages):
        # These details accompany a specific refusal. Alone they prove nothing.
        if _SIZE_REFUSAL in messages:
            messages -= _SIZE_DETAILS
        if _PARTITION_REFUSAL in messages:
            detail = (r"sbatch: error: (invalid partition specified: \S+|"
                      r"This job submission specifies an invalid partition: '[^']+'\. For a list of partitions, "
                      r"run 'sinfo --summarize'\.)")
            messages = {line for line in messages if not re.fullmatch(detail, line)}
        if _MEMORY_REFUSAL in messages:
            detail = (r"sbatch: error: This job submission requests the '[^']+' partition, but the requested memory "
                      r"per CPU \(\d+ MB\) exceeds the available memory per CPU \(\d+ MB\) for this partition\."
                      r"( Either request a partition that matches the requested memory per CPU, or request at most "
                      r"\d+ MB memory per CPU \(and when needed, increase the requested number of CPUs to increase "
                      r"the total memory\)\.)?")
            messages = {line for line in messages if not re.fullmatch(detail, line)}
        return messages
