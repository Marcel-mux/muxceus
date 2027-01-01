from backend.collectors.codex import classify_codex_origin


def test_classify_codex_origin_separates_t3_mobile_cli_and_subagents():
    assert classify_codex_origin("vscode", "T3 Code") == ("codex:t3code", "codex-t3")
    assert classify_codex_origin("vscode", "codex_chatgpt_android_remote") == ("codex:mobile", "codex-mobile")
    assert classify_codex_origin("exec", "codex_exec") == ("codex:cli", "codex-cli")
    assert classify_codex_origin("discord", "") == ("codex:discord", "codex-gateway")
    sub = '{"subagent":{"thread_spawn":{"agent_nickname":"Turing","depth":1}}}'
    assert classify_codex_origin(sub, "T3 Code") == ("codex:subagent:Turing", "codex-t3")


def test_discord_exec_and_interactive_cli():
    assert classify_codex_origin("exec", "codex_exec", discord_linked=True) == ("codex:discord", "codex-gateway")
    assert classify_codex_origin("cli", "codex_cli_rs") == ("codex:cli", "codex-cli")
    assert classify_codex_origin("vscode", "T3 Code", discord_linked=True)[1] == "codex-t3"
