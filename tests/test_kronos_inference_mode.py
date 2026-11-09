import unittest

import torch

from model.kronos import KronosPredictor
from model.module import MultiHeadCrossAttentionWithRoPE


class _ModuleStub:
    def __init__(self):
        self.training = True

    def to(self, device):
        return self

    def eval(self):
        self.training = False
        return self


class KronosInferenceModeTests(unittest.TestCase):
    def test_predictor_switches_model_and_tokenizer_to_eval(self):
        model = _ModuleStub()
        tokenizer = _ModuleStub()

        KronosPredictor(model, tokenizer, device="cpu")

        self.assertFalse(model.training)
        self.assertFalse(tokenizer.training)

    def test_eval_cross_attention_uses_full_context_without_dropout(self):
        layer = MultiHeadCrossAttentionWithRoPE(
            d_model=4,
            n_heads=1,
            attn_dropout_p=0.8,
            resid_dropout=0.0,
        )
        with torch.no_grad():
            layer.q_proj.weight.zero_()
            layer.q_proj.bias.zero_()
            layer.k_proj.weight.zero_()
            layer.k_proj.bias.zero_()
            layer.v_proj.weight.copy_(torch.eye(4))
            layer.v_proj.bias.zero_()
            layer.out_proj.weight.copy_(torch.eye(4))
            layer.out_proj.bias.zero_()
        layer.eval()

        query = torch.zeros(1, 1, 4)
        history = torch.tensor(
            [[[3.0, 0.0, 0.0, 0.0], [0.0, 6.0, 0.0, 0.0],
              [0.0, 0.0, 9.0, 0.0]]]
        )

        first = layer(query, history, history)
        second = layer(query, history, history)

        expected = torch.tensor([[[1.0, 2.0, 3.0, 0.0]]])
        torch.testing.assert_close(first, expected)
        torch.testing.assert_close(second, expected)


if __name__ == "__main__":
    unittest.main()
