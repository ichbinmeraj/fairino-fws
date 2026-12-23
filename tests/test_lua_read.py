"""A program is cut into tokens the way Lua cuts it (fws/lua_read.py).

Where a comment ends, where a string ends and where a line ends is decided in
one place, by Lua's rules, and every reader of a program asks there. Before
this each reader had its own idea, and each idea hid something: a `--` inside
a string took the rest of the line, a block comment took the code after it,
and a carriage return did not end a comment.

These tests need no interpreter. tests/test_pathcheck_reads_like_lua.py puts
the same questions to real Lua.
"""
from __future__ import annotations

import pytest

from fws import lua_read


def cut(source: str) -> list[tuple[str, str]]:
    return [(t.kind, t.text) for t in lua_read.tokens(source)]


class TestALineComment:
    @pytest.mark.parametrize("line_end", ["\n", "\r", "\r\n", "\n\r"])
    def test_it_ends_at_the_line_end(self, line_end):
        tokens = lua_read.tokens(f"-- note{line_end}MoveL")
        assert [(t.kind, t.text) for t in tokens] == [
            ("comment", "-- note"), ("name", "MoveL")]
        assert tokens[1].line == 2

    @pytest.mark.parametrize("ch", "\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029")
    def test_nothing_but_a_line_end_ends_it(self, ch):
        assert cut(f"-- note{ch}MoveL") == [("comment", f"-- note{ch}MoveL")]

    def test_a_gap_before_the_bracket_makes_it_a_line_comment(self):
        assert cut("-- [[ a\nb") == [("comment", "-- [[ a"), ("name", "b")]

    def test_a_half_bracket_makes_it_a_line_comment(self):
        assert cut("--[= a\nb") == [("comment", "--[= a"), ("name", "b")]

    def test_it_is_not_a_block(self):
        (token,) = lua_read.tokens("-- note")
        assert not token.block and token.inner == " note"


class TestABlockComment:
    def test_code_after_it_on_the_same_line_is_code(self):
        tokens = lua_read.tokens("--[[ note ]] MoveL")
        assert [(t.kind, t.text) for t in tokens] == [
            ("comment", "--[[ note ]]"), ("name", "MoveL")]
        assert tokens[0].block and tokens[0].inner == " note "

    def test_it_ends_at_the_bracket_of_its_own_level(self):
        tokens = lua_read.tokens("--[==[ a ]] b ]=] c ]==] d")
        assert [(t.kind, t.text) for t in tokens] == [
            ("comment", "--[==[ a ]] b ]=] c ]==]"), ("name", "d")]
        assert tokens[0].inner == " a ]] b ]=] c "

    def test_it_spans_lines_and_the_lines_are_counted(self):
        tokens = lua_read.tokens("--[[\na\r\nb\r]] c")
        assert tokens[1].text == "c" and tokens[1].line == 4

    def test_unfinished_it_runs_to_the_end(self):
        (token,) = lua_read.tokens("--[[ a\nMoveL(1)")
        assert token.kind == "comment" and token.block
        assert token.inner == " a\nMoveL(1)"


class TestAShortString:
    @pytest.mark.parametrize("source, string", [
        ('"a--b" c', '"a--b"'),
        ("'a--b' c", "'a--b'"),
        ('"it\'s" c', '"it\'s"'),
        (r'"a\"--" c', r'"a\"--"'),
        (r"'a\'--' c", r"'a\'--'"),
        (r'"a\\" c', r'"a\\"'),
        ('"" c', '""'),
    ])
    def test_it_ends_at_its_own_quote(self, source, string):
        assert cut(source) == [("string", string), ("name", "c")]

    @pytest.mark.parametrize("line_end", ["\n", "\r", "\r\n", "\n\r"])
    def test_a_backslash_carries_it_over_a_line_end(self, line_end):
        tokens = lua_read.tokens(f'"a\\{line_end}b" c')
        assert [t.kind for t in tokens] == ["string", "name"]
        assert tokens[1].line == 2

    def test_backslash_z_skips_the_line_ends_after_it(self):
        tokens = lua_read.tokens('"a\\z\n\n   b" c')
        assert [t.kind for t in tokens] == ["string", "name"]
        assert tokens[1].line == 3

    def test_unfinished_it_ends_at_the_line_end(self):
        """Lua refuses such a program. A reader that took the rest of the
        file for the string would see nothing in it, so this one goes on."""
        tokens = lua_read.tokens('x = "abc\nMoveL')
        assert [(t.kind, t.text) for t in tokens] == [
            ("name", "x"), ("op", "="), ("string", '"abc'), ("name", "MoveL")]
        assert tokens[3].line == 2

    def test_the_inside_is_what_is_between_the_quotes(self):
        (token,) = lua_read.tokens('"MoveL(1)"')
        assert token.inner == "MoveL(1)" and not token.block


class TestALongString:
    @pytest.mark.parametrize("source, string", [
        ("[[a--b]] c", "[[a--b]]"),
        ('[[ " ]] c', '[[ " ]]'),
        ("[==[ a ]] b ]==] c", "[==[ a ]] b ]==]"),
        ("[[ a [[ b ]] c", "[[ a [[ b ]]"),
        ("[[ \\]] c", "[[ \\]]"),
    ])
    def test_it_ends_at_the_bracket_of_its_own_level(self, source, string):
        assert cut(source) == [("string", string), ("name", "c")]

    def test_it_spans_lines_and_the_lines_are_counted(self):
        tokens = lua_read.tokens("x = [[\na\n]] c")
        assert tokens[2].block and tokens[2].inner == "\na\n"
        assert tokens[3].text == "c" and tokens[3].line == 3

    def test_an_index_is_not_a_long_string(self):
        assert cut("t[1]") == [("name", "t"), ("op", "["), ("number", "1"),
                               ("op", "]")]
        assert cut("t[=1]")[:3] == [("name", "t"), ("op", "["), ("op", "=")]


class TestNamesNumbersAndTheRest:
    def test_a_name_is_whole(self):
        assert cut("xMoveL MoveL2 _MoveL MoveL") == [
            ("name", "xMoveL"), ("name", "MoveL2"), ("name", "_MoveL"),
            ("name", "MoveL")]

    def test_a_field_and_a_join_are_told_apart(self):
        assert cut("a.b") == [("name", "a"), ("op", "."), ("name", "b")]
        assert cut("a..b") == [("name", "a"), ("op", ".."), ("name", "b")]
        assert cut("a...") == [("name", "a"), ("op", "...")]

    @pytest.mark.parametrize("number", [
        "7", "7.5", ".5", "7.", "1e3", "1E-3", "1e+3", "0x1F", "0x.8p-1"])
    def test_a_number_is_one_token(self, number):
        assert cut(f"x={number},") == [
            ("name", "x"), ("op", "="), ("number", number), ("op", ",")]

    def test_a_minus_is_not_part_of_the_number(self):
        assert cut("-7") == [("op", "-"), ("number", "7")]
        assert cut("1-7") == [("number", "1"), ("op", "-"), ("number", "7")]

    @pytest.mark.parametrize("op", ["==", "~=", "<=", ">=", "::", "//", "<<",
                                    ">>"])
    def test_a_two_character_sign_is_one_token(self, op):
        assert cut(f"a{op}b") == [("name", "a"), ("op", op), ("name", "b")]

    def test_an_equals_sign_alone_is_alone(self):
        assert cut("a=b") == [("name", "a"), ("op", "="), ("name", "b")]

    def test_what_lua_would_refuse_is_still_a_token(self):
        """A reader does not judge the program; it only must not lose its
        place. A character Lua has no use for is a token of its own."""
        assert cut("a @ b") == [("name", "a"), ("op", "@"), ("name", "b")]
        assert cut("a \x00 b") == [("name", "a"), ("op", "\x00"),
                                   ("name", "b")]

    def test_white_space_is_between_tokens(self):
        assert cut(" a\t\x0b\x0c b ") == [("name", "a"), ("name", "b")]

    def test_where_each_token_starts(self):
        source = "a = 'b' -- c\nMoveL"
        for token in lua_read.tokens(source):
            assert source[token.start:token.start + len(token.text)] \
                == token.text

    @pytest.mark.parametrize("source, line", [
        ("a\nb", 2), ("a\rb", 2), ("a\r\nb", 2), ("a\n\rb", 2),
        ("a\n\nb", 3), ("a\r\rb", 3), ("a\r\n\r\nb", 3), ("a\n\r\n\rb", 3),
        ("a\r\n\nb", 3),
    ])
    def test_lines_are_counted_the_way_lua_counts_them(self, source, line):
        assert lua_read.tokens(source)[-1].line == line

    def test_an_empty_program_has_no_tokens(self):
        assert lua_read.tokens("") == []
        assert lua_read.tokens(" \n\t") == []


def found(source: str, names=("MoveL", "MoveJ")) -> list[tuple]:
    return [(u.name, u.how, u.line) for u in lua_read.uses(source, set(names))]


class TestWhereANameIsUsed:
    def test_a_call_and_its_arguments(self):
        (use,) = lua_read.uses('MoveL(1, -2, f(3, 4), {5, 6}, "a,b")',
                               {"MoveL"})
        assert use.how == "call" and use.line == 1
        assert use.args == ("1", "-2", "f(3,4)", "{5,6}", '"a,b"')

    def test_two_words_of_an_argument_stay_two(self):
        """Written without the blank, `10 0` would read as a number."""
        (use,) = lua_read.uses("MoveL(not a, 10 0, 1 or b, - 2)", {"MoveL"})
        assert use.args == ("not a", "10 0", "1 or b", "-2")

    def test_a_call_with_no_arguments(self):
        (use,) = lua_read.uses("MoveL()", {"MoveL"})
        assert use.how == "call" and use.args == ()

    def test_a_comment_between_the_arguments_is_not_an_argument(self):
        (use,) = lua_read.uses(
            "MoveL(1, --[[ old, ) ]] 2, -- three, )\n 3)", {"MoveL"})
        assert use.args == ("1", "2", "3")

    def test_a_comment_between_the_name_and_the_bracket(self):
        (use,) = lua_read.uses("MoveL --[[ c ]] (1, 2)", {"MoveL"})
        assert use.how == "call" and use.args == ("1", "2")

    def test_a_call_spread_over_lines_is_where_its_name_is(self):
        (use,) = lua_read.uses("\nMoveL\n(1,\n2)", {"MoveL"})
        assert use.line == 2 and use.args == ("1", "2")

    def test_a_bracket_in_a_string_does_not_close_the_call(self):
        (use,) = lua_read.uses('MoveL(1, ")", 2)', {"MoveL"})
        assert use.args == ("1", '")"', "2")

    def test_a_call_that_is_never_closed(self):
        (use,) = lua_read.uses("MoveL(1, 2", {"MoveL"})
        assert use.how == "open call" and use.args == ("1", "2")

    def test_a_bracket_closed_by_another_kind_does_not_close_it(self):
        (use,) = lua_read.uses("MoveL(1, 2]", {"MoveL"})
        assert use.how == "open call"

    def test_a_call_inside_a_call_is_found_too(self):
        uses = lua_read.uses("MoveL(1, MoveJ(2, 3))", {"MoveL", "MoveJ"})
        assert [(u.name, u.how, u.args) for u in uses] == [
            ("MoveL", "call", ("1", "MoveJ(2,3)")),
            ("MoveJ", "call", ("2", "3"))]

    def test_only_the_names_asked_for(self):
        assert found("SetDO(1, 1) MoveL(1)") == [("MoveL", "call", 1)]
        assert found("xMoveL(1) MoveL2(1) MoveLMoveL(1)") == []

    @pytest.mark.parametrize("source", [
        "local m = MoveL", "pcall(MoveL, 1)", "t = {MoveL}", "(MoveL)(1)",
        "return MoveL", "m = cond and MoveL or MoveJ", "f(1, MoveL)",
        "x = MoveL .. ''", "MoveL.x = 1", "MoveL[1] = 1",
        "local m, n = MoveL, MoveL",
    ])
    def test_a_name_that_is_not_called_is_a_value(self, source):
        assert ("MoveL", "value", 1) in found(source)

    @pytest.mark.parametrize("source", [
        "MoveL = nil", "local MoveL = 1", "local MoveL", "a, MoveL = 1, 2",
        "local MoveL, a = 1, 2", "t = {MoveL = 1}",
    ])
    def test_a_name_that_is_written_to(self, source):
        """Writing to a name does not hand its function on. What is on the
        other side of the sign is judged on its own."""
        assert found(source) == [("MoveL", "assigned", 1)]

    def test_both_sides_of_an_assignment(self):
        assert found("local MoveL = MoveL") == [
            ("MoveL", "assigned", 1), ("MoveL", "value", 1)]
        assert found("MoveL = MoveL == nil") == [
            ("MoveL", "assigned", 1), ("MoveL", "test", 1)]

    @pytest.mark.parametrize("source", ["MoveL{1, 2}", 'MoveL"a"',
                                        "MoveL'a'", "MoveL[[a]]"])
    def test_a_call_without_brackets(self, source):
        assert found(source) == [("MoveL", "bare call", 1)]

    @pytest.mark.parametrize("source", [
        "function MoveL(a) end", "local function MoveL(a) end"])
    def test_a_function_of_the_programs_own(self, source):
        assert found(source) == [("MoveL", "defined", 1)]

    @pytest.mark.parametrize("source", [
        "if MoveL then x = 1 end",
        "if MoveL ~= nil then x = 1 end",
        "if MoveL == nil then x = 1 end",
        "if not MoveL then x = 1 end",
        'if type(MoveL) == "function" then x = 1 end',
        "if a and MoveL then x = 1 end",
    ])
    def test_a_name_that_is_only_asked_about(self, source):
        """`if type(MoveCart) == "function"` is how a program finds out what
        its controller has. The function goes nowhere, so nothing can call it
        by another name."""
        assert found(source) == [("MoveL", "test", 1)]

    @pytest.mark.parametrize("source", [
        "type = function(f) keep = f end\ntype(MoveL)",
        "local type = print\ntype(MoveL)",
        "function type(f) keep = f end\ntype(MoveL)",
        "local function type(f) keep = f end\ntype(MoveL)",
    ])
    def test_asking_type_counts_only_while_type_is_luas(self, source):
        assert found(source) == [("MoveL", "value", 2)]

    @pytest.mark.parametrize("source", [
        "x = t.type(MoveL)", "x = (type)(MoveL)", "x = type(MoveL, 1)",
        "x = type(MoveL) and MoveL", "x = MoveL or 1", "x = type(MoveL or 1)",
        # `not` asks about the whole of what follows, not about the name.
        "x = not MoveL.go", "x = not MoveL[1]", "x = not MoveL:go()",
    ])
    def test_what_only_looks_like_asking(self, source):
        assert ("MoveL", "value", 1) in found(source)

    def test_a_loop_over_the_name_is_not_asking(self):
        """`for k in MoveL do` calls MoveL on every pass, so a name in front
        of `do` is not taken for a question, in a `while` either."""
        assert found("for k in MoveL do end") == [("MoveL", "value", 1)]
        assert found("while MoveL do break end") == [("MoveL", "value", 1)]

    def test_after_a_dot_it_is_still_reported(self):
        (use,) = lua_read.uses("robot.MoveL(1)", {"MoveL"})
        assert use.how == "call" and use.qualified
        (use,) = lua_read.uses("robot:MoveL(1)", {"MoveL"})
        assert use.how == "call" and use.qualified
        (use,) = lua_read.uses('x = "a" .. MoveL(1)', {"MoveL"})
        assert use.how == "call" and not use.qualified

    def test_a_line_comment_holds_nothing(self):
        assert found("-- MoveL(1)\n--MoveL") == []


class TestWhatIsWrittenInsideAStringOrABlockComment:
    """Lua runs none of it. It is reported all the same, marked with where it
    stands: text in a string can be run with load(), and a block comment of a
    higher level is plain code to a Lua older than 5.1."""

    @pytest.mark.parametrize("source, inside", [
        ('x = "MoveL(1, 2)"', "string"),
        ("x = 'MoveL(1, 2)'", "string"),
        ("x = [[MoveL(1, 2)]]", "string"),
        ("x = [==[MoveL(1, 2)]==]", "string"),
        ("--[[ MoveL(1, 2) ]]", "block comment"),
        ("--[=[ MoveL(1, 2) ]=]", "block comment"),
    ])
    def test_a_call_written_there_is_found(self, source, inside):
        (use,) = lua_read.uses(source, {"MoveL"})
        assert (use.how, use.args, use.inside) == ("call", ("1", "2"), inside)

    def test_code_is_marked_as_code(self):
        (use,) = lua_read.uses("MoveL(1)", {"MoveL"})
        assert use.inside == ""

    def test_only_calls_are_found_there(self):
        """A message that names a move is not a move."""
        assert found('print("MoveL done") -- and\n--[[ MoveL is linear ]]') \
            == []

    def test_its_line_is_the_line_in_the_program(self):
        (use,) = lua_read.uses("x = 1\ny = [[\n\nMoveL(1)]]", {"MoveL"})
        assert use.line == 4
        (use,) = lua_read.uses("\n--[[ a\r\nb\rMoveL(1) ]]", {"MoveL"})
        assert use.line == 4

    def test_a_string_inside_a_block_comment(self):
        (use,) = lua_read.uses('--[[ x = "MoveL(1)" ]]', {"MoveL"})
        assert use.how == "call" and use.inside == "block comment"

    def test_what_is_written_there_cannot_take_the_code_after_it(self):
        """The inside is read on its own. An open bracket or an open quote in
        a comment ends with the comment."""
        uses = lua_read.uses(
            "--[=[ see [[ MoveL(9, ]=]\nMoveL(1, 2)\nx = ']]'", {"MoveL"})
        assert [(u.how, u.args, u.inside) for u in uses] == [
            ("open call", ("9",), "block comment"), ("call", ("1", "2"), "")]

    def test_it_can_be_left_out(self):
        assert lua_read.uses('x = "MoveL(1)"', {"MoveL"},
                             inside_too=False) == []
