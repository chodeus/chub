import pytest

from backend.util.path_map import translate_path

MAPPINGS = [
    {"arr_path": "/data", "local_path": "/mnt/data"},
    {"arr_path": "/data/media/", "local_path": "/mnt/media/"},
]


@pytest.mark.parametrize(
    "path, local",
    [
        ("/data/media/movies/A.mkv", "/mnt/media/movies/A.mkv"),
        ("/data/media", "/mnt/media"),
        ("/data/movies", "/mnt/data/movies"),
        ("/data2/movies", "/data2/movies"),
        ("/other/movies", "/other/movies"),
    ],
)
def test_the_longest_mapping_on_a_folder_boundary_wins(path, local):
    assert translate_path(path, MAPPINGS) == local


def test_without_mappings_the_path_stays():
    assert translate_path("/data/movies", []) == "/data/movies"
