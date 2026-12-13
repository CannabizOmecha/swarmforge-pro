import unittest

from rhverify.statement import parse_check_output, statement_fingerprint, strip_proof_and_prefix, tokenize_statement


class StatementTests(unittest.TestCase):
    def test_strip_full_declaration(self):
        self.assertEqual(strip_proof_and_prefix("theorem foo : ∀ x : Nat, x = x := by rfl"), "∀ x : Nat, x = x")

    def test_alpha_normalization(self):
        left = "∀ (x : Nat), x = x"
        right = "∀ (y : Nat), y = y"
        self.assertEqual(tokenize_statement(left), tokenize_statement(right))
        self.assertEqual(statement_fingerprint(left), statement_fingerprint(right))
        self.assertNotEqual(statement_fingerprint("∀ (x : Nat), x = x"), statement_fingerprint("∀ (x : Nat), x = 0"))

    def test_parse_check_output_multiline(self):
        output = "Foo.bar : ∀ (x : Nat),\n  x = x\nOther.baz : Nat\n"
        self.assertEqual(parse_check_output(output, "Foo.bar"), "∀ (x : Nat), x = x")


if __name__ == "__main__":
    unittest.main()
