import Aegis.Spec
import Aegis.Impl.Journal.Base
import Aegis.Impl.Journal.Engine

namespace Aegis.Impl

/-- The storage engine run by `aegis` (see `Main.lean`) and named by every obligation. -/
def engine : Aegis.Spec.Engine := ⟨Journal.Mem, Journal.recover, Journal.step⟩

end Aegis.Impl
