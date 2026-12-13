"""Write the planned comparison to standard output before running the solvers."""

import json
from pathlib import Path

from praxic.presets import preset_protocol

if __name__ == "__main__":
    protocol = preset_protocol(
        Path(__file__).with_name("preset.json"),
        baseline="euler",
        candidate="heun",
        cases=[{"case": "slow"}, {"case": "fast"}],
        units={"progress": "steps", "quality": "fraction", "cost": "calls"},
        budget=8,
    )
    print(json.dumps(protocol, indent=2))
