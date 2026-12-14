# Import an Eigen solver without a main function

In Studio, choose **Import method**, then **C++ library**. Use this adapter
for a trusted, self-contained C++ header that defines one unambiguous free
function with this type.

```cpp
Eigen::VectorXd solve(const Eigen::MatrixXd& A, const Eigen::VectorXd& b)
```

You can change the name or qualify it with a namespace, for example
`linear::solve`. Use the exact parameter and return types. Overloads,
templates, member functions, other signatures (including `noexcept`),
programs with `main`, extra local headers, separate object files and custom
link flags are outside this adapter. For other interfaces, supply an
[executable module](modules.md) with its own wrapper.

## Try it

Use a Linux project with a C++17-capable `g++` on PATH, Eigen 3 under
`/usr/include/eigen3` and `/usr/include/nlohmann/json.hpp`. These optional
build dependencies are commonly provided by `g++`, `libeigen3-dev` and
`nlohmann-json3-dev`. Studio does not install them.

1. Copy [eigen_solve.hpp](../examples/imports/eigen_solve.hpp) unchanged
   into the project. Enter its project-relative path, function `solve`
   and new module name `eigen-solve`.
2. Choose **Review adapter**. Inspect the header, generated C++ wrapper,
   manifest and build command. Review only reads files. The compiler checks
   the signature during the next step.
3. Trust the source and local toolchain only if you have reviewed them.
   Choose **Compile and create module**. The build runs with your permissions
   and has a 60-second limit. It never invokes the resulting solver.
4. Save the following data as `system.json` in the project.

   ```json
   {"A":[[3,1],[1,2]],"b":[9,8]}
   ```

5. In Experiment, enter the path and choose **Add to graph**, or choose
   **Finish** to keep the module on disk. To run it explicitly from the
   project root, use the CLI.

   ```sh
   praxic module run modules/eigen-solve --input system=system.json --copy-to results
   ```

The example writes `[2.0,3.0]` to `results/solution.json`. Both ports have
type `json`. The required `system` input holds a nonempty square numeric
matrix in row order and a matching numeric vector. The `solution` output
must contain one finite number per row. The example rejects singular
matrices. Other solvers decide how to handle singularity and conditioning.
The adapter checks shape and finiteness only, so verify numerical accuracy
separately.

## What is preserved

The review digest binds the project, header path and bytes, generated code,
manifest, destination and build command. Changing these requires a fresh
review. Compilation uses the reviewed snapshot in a private folder while
holding the project lock. Publication refuses to replace even an empty
directory. Use a trusted project and toolchain. The compiler is unsandboxed,
and the review does not pin system headers or compiler binaries.

The new v1 module declares `"x-operation": "solve"`, executable entry
`solver` and code files `library.hpp` and `adapter.cpp`. The original file
stays untouched. The snapshot can run on a compatible Linux system with
matching runtime libraries without the original source tree or development
headers. Editing a source copy does not rebuild the executable. Import
a new snapshot under another name to compile a revision.
