"""Reuse the answers of a walk through declarations in one syntax tree."""


class BindingMemo:
    """Remember completed answers, including a completed 'unknown'.

    A read of an active binding cuts a cycle. The answer can then depend on
    where the walk started, even when another branch supplies a definite
    value. Keep the answers of independent branches, but none of the calls
    that were open at the cut.
    """

    def __init__(self):
        self.answers = {}
        self.active = set()
        self.cuts = 0

    def read(self, key, compute, *, cycle=None, binding=None):
        # A different type or depth can require a different answer without
        # making a recursive reference a new declaration.
        if binding is None:
            binding = key
        if binding in self.active:
            self.cuts += 1
            return cycle
        if key in self.answers:
            return self.answers[key]
        before = self.cuts
        self.active.add(binding)
        try:
            answer = compute()
        finally:
            self.active.remove(binding)
        if self.cuts == before:
            self.answers[key] = answer
        return answer
