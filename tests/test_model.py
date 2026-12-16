import torch

from loadforecast.model import TimeBase, TimeBaseConfig, count_parameters, orthogonal_loss


def test_output_shape_and_param_count_matches_paper():
    cfg = TimeBaseConfig(seq_len=720, pred_len=24, period_len=24, basis_num=6)
    model = TimeBase(cfg)
    y, l_orth = model(torch.randn(4, 720, 1))
    assert y.shape == (4, 24, 1)
    assert l_orth.ndim == 0
    # Paper Theorem 3.1: R/P*T + (R+1)/P*L + R = 6/24*720 + 7/24*24 + 6 = 193
    assert count_parameters(model) == 193


def test_non_divisible_lengths_are_padded():
    model = TimeBase(TimeBaseConfig(seq_len=100, pred_len=30, period_len=24, basis_num=4))
    y, _ = model(torch.randn(2, 100, 3))
    assert y.shape == (2, 30, 3)


def test_orthogonal_loss_zero_for_orthogonal_basis():
    q, _ = torch.linalg.qr(torch.randn(24, 6))   # 6 orthonormal columns
    assert orthogonal_loss(q.unsqueeze(0)).item() < 1e-5
    assert orthogonal_loss(torch.ones(1, 24, 6)).item() > 1.0


def test_constant_daily_profile_is_reproduced_with_zero_weights():
    # With period norm and zeroed layers, the forecast is the mean daily profile of the input.
    model = TimeBase(TimeBaseConfig())
    for p in model.parameters():
        torch.nn.init.zeros_(p)
    day = torch.sin(torch.linspace(0, 6.28, 24))
    x = day.repeat(30).view(1, 720, 1)
    y, _ = model(x)
    assert torch.allclose(y.view(-1), day, atol=1e-5)
