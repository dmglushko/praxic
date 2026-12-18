import Lean

/- Inspect the environment after compilation. The original source files need no
   commands, annotations or imports from this inspector. -/
open Lean Meta

private def category : ConstantInfo → String
  | .axiomInfo _ => "axiom"
  | .thmInfo _ => "theorem"
  | .defnInfo _ => "definition"
  | .opaqueInfo _ => "opaque"
  | .inductInfo _ => "inductive"
  | .ctorInfo _ => "constructor"
  | .recInfo _ => "recursor"
  | .quotInfo _ => "quotient"

private def conditions (type : Expr) : MetaM (Array Json) :=
  forallTelescope type fun xs _ => do
    let mut result := #[]
    for x in xs do
      let d ← x.fvarId!.getDecl
      if ← isProp d.type then
        result := result.push <| Json.mkObj [
          ("name", toJson d.userName.eraseMacroScopes), ("type", toJson (← ppExpr d.type).pretty)]
    return result

/- A literal may be compared to an observation on request. Check the actual
   constant too, since the user can supply a different OfNat instance. -/
private def integer? (ci : ConstantInfo) : MetaM (Option Int) := do
  let env ← getEnv
  if ci.type.isConstOf ``Int then
    if let some n ← getIntValue? ci.value! then
      if Kernel.isDefEqGuarded env {} (mkConst ci.name) (mkIntLit n) then return some n
  if ci.type.isConstOf ``Nat then
    if let some n ← getNatValue? ci.value! then
      if Kernel.isDefEqGuarded env {} (mkConst ci.name) (mkNatLit n) then return some n
  return none

private def inspectDecls (mods goals : Array Name) : MetaM Json := do
  let env ← getEnv
  let mut todo := #[]
  for mod in mods do
    let some idx := env.getModuleIdx? mod | throwError "missing module {mod}"
    todo := todo ++ env.header.moduleData[idx.toNat]!.constNames
  let targets ← goals.mapM getConstInfo
  let mut seen : NameSet := {}
  let mut rows := []
  while let some name := todo.back? do
    todo := todo.pop
    if seen.contains name then continue
    seen := seen.insert name
    let ci ← getConstInfo name
    let some mod ← findModuleOf? name | throwError "missing module for {name}"
    let types := ci.type.getUsedConstants
    let body := match ci.value? (allowOpaque := true) with
      | some v => v.getUsedConstants
      | none => match ci with
        | .inductInfo v => v.ctors.toArray
        | .recInfo v => v.all.toArray
        | _ => #[]
    todo := todo ++ types ++ body
    let mut fields := [
      ("module", toJson mod), ("category", toJson (category ci)),
      ("type", toJson (← ppExpr ci.type).pretty),
      ("type_uses", toJson types), ("body_uses", toJson body)]
    if mods.contains mod || ci.isAxiom then
      let some idx := env.getModuleIdx? mod | throwError "missing module {mod}"
      let mut matchesGoal := #[]
      for goal in targets do
        let expected := if goal.type.isProp then mkConst goal.name else goal.type
        if Kernel.isDefEqGuarded env {} ci.type expected then
          matchesGoal := matchesGoal.push goal.name
      let axs ← collectAxioms name
      todo := todo ++ axs
      if let some ranges ← findDeclarationRanges? name then
        let r := ranges.range
        fields := ("range", toJson #[r.pos.line, r.pos.column, r.endPos.line, r.endPos.column]) :: fields
      if ci.isDefinition then
        fields := ("value", toJson (← ppExpr ci.value!).pretty) :: fields
        if let some n ← integer? ci then
          fields := ("integer", toJson n) :: fields
      if let .thmInfo thm := ci then
        let term ← withOptions (·.setBool `pp.proofs true) (ppExpr thm.value)
        fields := ("proof_term", toJson term.pretty) :: fields
      let explicit ← withOptions (fun o => ((o.setBool `pp.explicit true).setBool
        `pp.notation false).setBool `pp.universes true) (ppExpr ci.type)
      fields := fields ++ [
        ("explicit_type", toJson explicit.pretty),
        ("private", toJson (isPrivateName name)),
        ("module_system", toJson env.header.moduleData[idx.toNat]!.isModule),
        ("axioms", toJson axs), ("conditions", toJson (← conditions ci.type)),
        ("type_constant", toJson ci.type.consumeMData.constName?),
        ("matches", toJson matchesGoal), ("unsafe", toJson ci.isUnsafe)]
    rows := (name.toString, Json.mkObj fields) :: rows
  return Json.mkObj rows

unsafe def main (args : List String) : IO Unit := do
  initSearchPath (← findSysroot)
  enableInitializersExecution
  let mods := args.toArray.map String.toName
  let env ← importModules (mods.map fun m => { module := m }) {} (loadExts := true)
  let targets ← IO.FS.readFile ".inspector/goals.json"
  let goals : Array String ← IO.ofExcept (Json.parse targets >>= fromJson?)
  let ctx : Core.Context := {
    fileName := "<inspector>"
    fileMap := default
    options := ({} : Options).setBool `pp.fullNames true }
  let records ← (inspectDecls mods (goals.map String.toName)).run' |>.toIO' ctx { env }
  let mut index := []
  for mod in args do
    let text ← IO.FS.readFile (mod.replace "." "/" ++ ".ilean")
    index := (mod, ← IO.ofExcept (Json.parse text)) :: index
  IO.println (Json.mkObj [("declarations", records), ("index", Json.mkObj index)]).compress
