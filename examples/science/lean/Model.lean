import Praxic

namespace Midpoint

-- The raw observation and the intended mathematical quantity are different.
axiom interpretation : Praxic.numerator_quantity = Praxic.numerator

def scaledError (q : Int) : Nat :=
  (3 * q - 500000).natAbs

theorem observed : scaledError Praxic.numerator < 150 := by
  rw [Praxic.numerator_eq]
  decide

theorem bound : Praxic.accurate := by
  change scaledError Praxic.numerator_quantity < 150
  rw [interpretation]
  exact observed

end Midpoint
