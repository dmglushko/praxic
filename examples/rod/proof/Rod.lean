import Praxic
open Praxic

/-- What the numbers and the mesh judgment say about the exact solution. -/
theorem exact_peak_bound : exactPeak ≤ peak + 2 * error := by
  have h := mesh_error_holds
  unfold mesh_error at h
  exact h

theorem rod_is_safe : safe := by
  have bound := exact_peak_bound
  have model := model_holds_holds
  unfold model_holds at model
  unfold safe
  have := peak_eq
  have := error_eq
  have := limit_eq
  grind
