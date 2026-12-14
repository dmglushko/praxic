# Import a command or Python function

In Studio, choose **Import method** in Experiment or Modules. Suggestion,
review and creation read your files without running your program. Run a
trusted module explicitly through the usual [workflow](workflows.md) or
[module](modules.md) commands. Runs are unsandboxed. For a C++ header
without an executable, see the separate [Eigen adapter](library-adapter.md).

## Map a command

Enter a working example with project-relative paths.

```sh
./solver --system system.json --solution answer.json --tol 1e-6
```

1. Choose **Suggest mapping**. Check the guesses, including positional
   arguments and flags. Keep the three flags fixed. Map `system.json` to
   the `system` input, `answer.json` to the `solution` output and the
   tolerance to a float setting named `tol`. Use type `json` on both ports.
2. Set **Operation** to `solve` and **Implementation name** to `native`.
   Use the same operation for interchangeable methods. It is stored as
   `x-operation` in the manifest.
3. Choose **Review module**. Check the invocation, defaults, file list,
   mapping and adapter. Choose **Create module** to save in a new folder.
   In Experiment, **Add to graph** connects the example input when available.
   You can also run the saved module from the project root.

   ```sh
   praxic module run modules/native --input system=system.json --set tol=0.0001
   ```

The program must be an executable file in the project. For a Python script,
`python script.py ...` or `python3 script.py ...` uses the project's runtime.
Use quotes to group arguments. There is no shell expansion, piping or
redirection. One command per line runs in order in a shared temporary
directory as one cached stage. For an intermediate file, use the same fixed
relative filename in each command. A failed command stops the sequence.
Only the final command's stdout is available as a result.

## Import a solver and an independent checker

Choose **Python function** and enter a project file and function name.
Studio reads top-level synchronous definitions with explicit parameters.
An optional example such as `solve('system.json', tol=1e-6)` or
`solve(system, tol=1e-6)` supplies scalar literals or input names.
Choose **Decoded JSON** for a function expecting data, or **File path**
for one that opens a file. Choose **Use default** to omit an optional
argument. For a returned list, select **JSON file** and name the port
`solution`. Give the module its own name and operation `solve`.

Import `check(system, solution)` from the checker's file as a separate
method. Leave its example blank. Map both parameters to inputs of type
`json` with **Decoded JSON**. Leave the solution example path empty.
Select **Scalar metric** and name it `error`. Connect the original
system and a solver's solution to the checker. A finite numeric return
becomes both a metric and a JSON output. A command can do the same by
printing just a number.

Use **Add metric** to select numbers in a returned object, final JSON
stdout or JSON output file. Use a JSON pointer such as `/stats/error` or
`/scores/0`, or leave it empty for a scalar. Missing fields, booleans and
non-finite scores fail the run.

## Files and configuration

- List extra local code files explicitly. Program, helper and template
  paths use portable [module paths](modules.md). Use regular files inside
  the project without symbolic links. Data inputs remain external. Path
  inputs are copied into scratch, so their filenames may change. Output
  paths are relative to scratch.
- Enter one template and map its argument to **Config file**. Studio
  exposes nested scalar fields individually. At run time it rewrites a
  scratch copy at the same relative path. Comments and formatting can
  change. Use a root mapping with string keys and scalar leaves. INI
  values are strings and inherited defaults are unsupported. YAML aliases
  are unsupported. For YAML or TOML, install `praxic[imports]` in both
  Studio and the project runtime.
- Enter environment overrides as `NAME=value`, one per line. Fixed values
  are stored in the module. Never enter secrets. External packages,
  system libraries and inherited environment changes are untracked.
- Creation refuses an existing folder or a stale review. The new v1 module
  includes read-only copies of declared sources and templates, a generated
  entry and its mapping. The cache tracks their contents. Changes to the
  originals have no effect. Import a revision into a new folder.
