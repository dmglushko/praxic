Read TASK.md, conduct the study and complete FEEDBACK.md. Your only workspace
is /work. For every operation use the following command, passing a shell script
as standard input. Each invocation starts in /work. Files there persist.
Do not use other tools or host paths, search for earlier studies or delegate.

```sh
python3 -B LAB exec WORKSPACE bash -s <<'SCRIPT'
cat TASK.md
SCRIPT
```
