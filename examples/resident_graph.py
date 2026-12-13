"""Measure the AC component of a signal and check it against statistics.pstdev."""

from array import array
from math import fsum, isclose, sin, sqrt, tau
from statistics import fmean, pstdev

from praxic.resident import ResidentSession
from praxic.resident_graph import ResidentGraph


def center(samples, offset):
    return array("d", (x - offset for x in samples))


def rms(samples):
    return sqrt(fsum(x * x for x in samples) / len(samples))


def main():
    # A sensor with a DC offset and two harmonics. Removing the mean makes
    # the RMS amplitude equal to the population standard deviation.
    samples = array("d", (12 + 3 * sin(tau * i / 64) + sin(tau * i / 32) for i in range(4096)))
    size = len(samples) * samples.itemsize
    with ResidentSession({"cpu": 2 * size + 8}) as session:
        raw = session.put(samples, nbytes=size)
        graph = ResidentGraph(session)
        graph.input("signal", raw)
        graph.stage("offset", fmean, "signal", device="cpu", nbytes=8)
        graph.stage("ac", center, "signal", "offset", device="cpu", nbytes=size)
        graph.stage("amplitude", rms, "ac", device="cpu", nbytes=8)

        with graph.run("amplitude") as run:
            amplitude = session.get(run.outputs["amplitude"])
            if not isclose(amplitude, pstdev(samples), rel_tol=1e-12):
                raise ArithmeticError("AC amplitude disagrees with the reference")
            print(f"AC RMS = {amplitude:.6f}")
            print("Predicted peak bytes", run.report["peak_bytes"]["cpu"])
            print("Observed peak bytes", session.peak())
            for step in run.report["stages"]:
                print(
                    step["name"],
                    "released",
                    step["release"],
                    "live bytes",
                    step["live_after"]["cpu"],
                )


if __name__ == "__main__":
    main()
