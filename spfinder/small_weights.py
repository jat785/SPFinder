"""Official Qwen3-VL-2B revisions and file sizes / SHA-256 digests."""

REVISIONS = {
    "instruct": "89644892e4d85e24eaac8bacfd4f463576704203",
    "thinking": "33e0ad94c327808ebc7d3bbc97e78e600f1eeecd",
}
COMMON = {
    "config.json": (
        1505,
        "bec4b3d446efa05807365c9e1cec03ac590836879d02f3a6da879971154bdd3b",
    ),
    "merges.txt": (
        1671839,
        "599bab54075088774b1733fde865d5bd747cbcc7a547c5bc12610e874e26f5e3",
    ),
    "preprocessor_config.json": (
        390,
        "27225450ac9c6529872ee1924fcb0962ff5634834f817040f444118116f4e516",
    ),
    "tokenizer.json": (
        7032403,
        "a5d85b6dcc535e6b93115a9ef287e6132fdbf30270da6218194ba742261173c7",
    ),
    "video_preprocessor_config.json": (
        385,
        "7768af27c1fafa9cc9011c1dc20067e03f8915e03b63504550e11d5066986d13",
    ),
    "vocab.json": (
        2776833,
        "ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910",
    ),
}
FILES = {
    "instruct": {
        **COMMON,
        "chat_template.json": (
            5502,
            "6f8a6a55027e3da5160105556cda5dd69f6423f1c32645f6730d32de7773d0c4",
        ),
        "generation_config.json": (
            269,
            "1e241830b48b397cb0900101421df5450baddc7adf01e5fc86b5615865f3bae4",
        ),
        "model.safetensors": (
            4255140312,
            "7de1838c87a5349b016c26a1c3f7d2bc400a3d485f95ef39a7059ffd734977a0",
        ),
        "tokenizer_config.json": (
            10868,
            "c2da771801886ad9ae98181793ffd3dfb7f1af30f6f7c6a4e15d7dbba52e2399",
        ),
    },
    "thinking": {
        **COMMON,
        "chat_template.json": (
            5410,
            "efad756db13feb8e8c5fe1341713bf18b82e91916b978d36b7c043f2b1bedf5f",
        ),
        "generation_config.json": (
            270,
            "fe72e86576da6dc6886b1083d9216296dcfa085e7a86feb3c8888a1faa52e656",
        ),
        "model.safetensors": (
            4255140312,
            "d889ae8b5bffcfce115bc64e47601b1e90ce44b1d9f40ed78e620fd22417d888",
        ),
        "tokenizer_config.json": (
            10781,
            "7b501e639b4d107a23effbe30390ee33d553f722467f7ac8e2744d7ff5d3a7d5",
        ),
    },
}
