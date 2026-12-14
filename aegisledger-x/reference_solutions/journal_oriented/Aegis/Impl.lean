import Aegis.Spec
import Aegis.Impl.Journal.Base
import Aegis.Impl.Journal.Engine

namespace Aegis.Impl

/-- Engine A, the journal-oriented reference engine. -/
def engine : Aegis.Spec.Engine := ⟨Journal.Mem, Journal.recover, Journal.step⟩

end Aegis.Impl
