import Lean

/- List the declarations of compiled modules and what each one uses.
   Run with: lean --run Inspect.lean Module... -/
open Lean Meta

private def category : ConstantInfo → String
  | .axiomInfo _ => "axiom"
  | .thmInfo _ => "theorem"
  | _ => "definition"

private def rows (mods : Array Name) : MetaM (Array Json) := do
  let env ← getEnv
  let mut result := #[]
  for mod in mods do
    let some idx := env.getModuleIdx? mod | throwError "missing module {mod}"
    for name in env.header.moduleData[idx.toNat]!.constNames do
      let some info := env.find? name | continue
      let body := match info.value? (allowOpaque := true) with
        | some v => v.getUsedConstants
        | none => match info with
          | .inductInfo v => v.ctors.toArray
          | _ => #[]
      let typeUses := info.type.getUsedConstants
      let proved := info matches .thmInfo _
      let axs ← if proved then collectAxioms name else pure #[]
      let explicitType ← withOptions (pp.all.set · true) (ppExpr info.type)
      result := result.push <| Json.mkObj [
        ("name", toJson name), ("module", toJson mod), ("category", toJson (category info)),
        ("hidden", toJson (name.isInternalDetail || isPrivateName name)),
        ("type", toJson (← ppExpr info.type).pretty),
        ("explicit", toJson explicitType.pretty),
        ("typeUses", toJson typeUses),
        ("goal", toJson info.type.consumeMData.constName?),
        ("uses", toJson (typeUses ++ body)),
        ("axioms", toJson axs)]
  return result

unsafe def main (args : List String) : IO Unit := do
  initSearchPath (← findSysroot)
  enableInitializersExecution
  let mods := args.toArray.map String.toName
  let env ← importModules (mods.map fun m => { module := m }) {} (loadExts := true)
  let ctx : Core.Context := {
    fileName := "<inspect>", fileMap := default
    options := ({} : Options).setBool `pp.fullNames true }
  let (found, _) ← ((rows mods).run').toIO ctx { env }
  IO.println (toJson found).compress
