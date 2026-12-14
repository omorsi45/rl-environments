import Aegis

def main (args : List String) : IO UInt32 := Aegis.Runtime.mainWith Aegis.Impl.engine args
