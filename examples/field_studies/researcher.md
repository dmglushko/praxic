Read TASK.md, conduct the study, and complete FEEDBACK.md. Your only workspace
is /work. Run every operation through the command below (passing a shell script
on stdin; each call starts in /work and files persist). Do not use other tools,
host paths, earlier studies, or subagents, because this test measures what a
single fresh researcher can do inside the isolated workspace.

```sh
python3 -B LAB exec WORKSPACE bash -s <<'SCRIPT'
cat TASK.md
SCRIPT
```
