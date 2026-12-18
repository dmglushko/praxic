import Model

namespace Midpoint

theorem usable : scaledError Praxic.numerator_quantity < 200 :=
  Nat.lt_trans bound (by decide)

end Midpoint
