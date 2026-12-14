# Compare two solvers in Studio

This rehearsal starts with standalone programs. Neither solver imports
Praxic or knows its flag conventions. The example uses synthetic data and
small, deliberately different implementations so you can check each
failure independently. This automated rehearsal measures program behavior.
First-time usability and the 15-minute target still need a user trial.

## Start with a working command

From the repository root, copy these files into a **new** project. Use
a local environment with Praxic installed, a C++17 compiler and
`nlohmann/json.hpp`. The optional library step also needs Eigen 3.

```sh
lab=$(mktemp -d)
cp examples/imports/* "$lab/"
cd "$lab"
g++ -std=c++17 jacobi.cpp -o jacobi
./jacobi --system system.json --solution x.json --tol 1e-6
praxic studio .
```

[Jacobi](jacobi.cpp) stops when the maximum absolute residual is small
relative to the maximum absolute value of the right-hand side. The
[Python function](relax.py) stops on an absolute residual. Its ordinary
call is `relax(system, tol=1e-6)`, where `system` is the decoded
[fixture](system.json). Both return a vector in equation order by default.

## Make the three blocks

1. In **Experiment**, choose **Import method**, paste the command starting
   with `./jacobi` and choose **Suggest mapping**. Set **Operation** to
   `solve`. Check the input `system`, output `solution` and float setting
   `tol`. Both file types should be `json`. Review the invocation, create
   the module and choose **Add to graph**. Existing `x.json` stays intact.
2. Choose **Import method → Python function**. Enter `relax.py` and the
   example call above. Set **Operation** to `solve`, pass `system` as
   **Decoded JSON** and name the returned JSON file `solution`. Review,
   create and add it. Check that the diagram shows one input feeding
   both stages.
3. Import [residual.py](residual.py) as a Python function. The checker
   takes `system` and `solution` as decoded JSON. Keep the solution example
   path empty. Select **Scalar metric** and name it `residual`. Review,
   create and choose **Finish**. The comparison will add both checker uses.

## Check the original equations

Select **jacobi → Compare paths**. Check **relax** for path B. Use each
path's solution as the result, the independent `residual` checker,
`solution` as its result input and `inputs.system` for its reference.
Choose **At most** and enter `1e-6`. The rule is
$\lVert Ax-b\rVert_\infty / \lVert b\rVert_\infty \leq 10^{-6}$.
The checker reads the original system, ignores both solvers' stopping
criteria and rejects a zero denominator.

Choose **Add comparison → Save graph → Run locally**. Confirm only
after reviewing the code. In **Review**, expand **Settings, stage costs
and cache use**. For each follow-up, return to **Experiment**, select
**relax**, change its settings, choose **Save settings** and run again.

| Python tol | Order | Approximate relative residual | Expected |
| --- | --- | ---: | --- |
| `1e-6` | `forward` | 0.000298 | Fail, absolute tolerance too loose |
| `1e-10` | `reverse` | 1.2 | Fail, solution values in the wrong order |
| `1e-10` | `forward` | 0.0000000197 | Pass |

Jacobi should pass at about 0.000000922. On a fresh project with the
default cache, only Python and its checker execute on the two follow-ups.
The first failure has a simple scale explanation. The largest absolute
entry of `b` is 0.001, so a relative target of `1e-6` allows an absolute
residual of just `1e-9`. The checker detects a failure. Identifying its
cause requires inspecting the methods and varying one factor at a time.

## Replace an implementation

Import [eigen_solve.hpp](eigen_solve.hpp) through the
[optional C++ library adapter](../../docs/library-adapter.md). Review
the generated code and explicitly authorize compilation. Add the module
to the graph with `system.json`, then select **relax → Replace**.
Choose **eigen_solve** and verify the source and result. Save and run.
The Eigen solver should pass close to machine precision. Jacobi and its
checker are still cache hits. Reopen the first report to see the original
failure and threshold. The Python module is still in the project.

## Repeat the browser checks

From the checkout, with a matching Studio and runtime installed, run

```sh
python -m pip install -e '.[test,imports]' playwright
python -m playwright install chromium
PRAXIC_TEST_BROWSER=1 python -m pytest -q -rs tests/test_web_methods.py tests/test_composites.py tests/test_library_adapter.py
```

The solver test builds in a temporary project and drives a real loopback
Studio. It checks the original files, both failures, recovery, cache
decisions and, when available, the Eigen replacement. The separate
signal test compares one smoothing pass with two across six branches
using a clean reference series. A text-processing test captures two
commands as one stage, passes a fixed environment variable and varies
a nested configuration field. It checks the resulting word counts and
the original template. These checks do not establish speed rankings.
