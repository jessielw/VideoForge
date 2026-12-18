import pytest

from videoforge.core.macros import MacroDoc, expand, names, unknown

VALUES = {
    "ffmpeg": "C:/Program Files/ffmpeg/ffmpeg.exe",
    "source": "D:/Movies/A Film (2001)/a film.mkv",
    "track": "2",
    "filters": ("-af", "aformat=channel_layouts=5.1"),
    "none": (),
    "empty": "",
    "opt:level": "8",
}


def test_paths_with_spaces_stay_one_argument():
    argv = expand("%ffmpeg% -i %source% -map 0:a:%track%", VALUES)
    assert argv == ("C:/Program Files/ffmpeg/ffmpeg.exe", "-i", "D:/Movies/A Film (2001)/a film.mkv", "-map", "0:a:2")


def test_quotes_group_words_around_macros():
    assert expand('-metadata "title=%track% ch"', VALUES) == ("-metadata", "title=2 ch")


def test_list_macros_splice():
    assert expand("%ffmpeg% %filters% -c:a flac", VALUES)[1:4] == ("-af", "aformat=channel_layouts=5.1", "-c:a")
    assert expand("x %none% y", VALUES) == ("x", "y")


def test_list_macro_inside_a_longer_argument_is_refused():
    with pytest.raises(ValueError, match="list of arguments"):
        expand("x=%filters%", VALUES)


def test_a_whole_argument_empty_macro_stays_an_empty_argument():
    assert expand("a %empty% b", VALUES) == ("a", "", "b")


def test_percent_escape():
    assert expand("-f segment out%%03d.flac %%track%%", VALUES) == ("-f", "segment", "out%03d.flac", "%track%")
    assert expand("100%%", VALUES) == ("100%",)
    assert expand("50% off", VALUES) == ("50%", "off")  # a lone % is literal


def test_options():
    assert expand("-compression_level %opt:level%", VALUES) == ("-compression_level", "8")
    with pytest.raises(ValueError, match="no option 'depth'"):
        expand("%opt:depth%", VALUES)


def test_unknown_macro():
    with pytest.raises(ValueError, match=r"Unknown macro %sourse%"):
        expand("%ffmpeg% -i %sourse%", VALUES)


def test_bad_templates():
    with pytest.raises(ValueError, match="unclosed"):
        expand('%ffmpeg% "-i', VALUES)
    with pytest.raises(ValueError, match="empty"):
        expand("   ", VALUES)


def test_names_and_unknown():
    t = "%ffmpeg% -i %source% %filters% %opt:level% %%x%% %source%"
    assert names(t) == ["ffmpeg", "source", "filters", "opt:level"]
    assert unknown(t + " %bogus%", ["ffmpeg", "source", "filters"]) == ["bogus"]


def test_macro_doc_token():
    assert MacroDoc("source", "The source file").token == "%source%"  # noqa: S105
