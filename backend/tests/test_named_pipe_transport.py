from facevault.service.named_pipe_proxy import PIPE_NAME, NamedPipeProxy


def test_production_named_pipe_contract():
    assert PIPE_NAME == "FaceVault"
    assert NamedPipeProxy is not None
