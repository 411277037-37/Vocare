"""Prepare the official PaddleOCR v3.3.2 mobile recognition config for a CPU pilot."""
from __future__ import annotations

import argparse
from pathlib import Path

import yaml


def configure(source, dataset, checkpoint, output):
    if checkpoint.suffix != ".pdparams" or not checkpoint.is_file():
        raise ValueError(f"Expected a local Paddle training checkpoint: {checkpoint}")
    config = yaml.safe_load(source.read_text(encoding="utf-8"))
    config["Global"].update(
        use_gpu=False, distributed=False, seed=20261129, epoch_num=1,
        print_batch_step=5, save_epoch_step=1, eval_batch_step=[0, 10**9],
        cal_metric_during_train=False, pretrained_model=str(checkpoint.with_suffix("")),
        save_model_dir=str(output / "checkpoints"), save_inference_dir=str(output / "inference"),
    )
    config["Optimizer"]["lr"] = {"name": "Const", "learning_rate": 0.00001}
    training = config["Train"]
    # Use the same input shape as evaluation. Synthetic degradations are
    # already part of the dataset, so additional random augmentation is off.
    training.pop("sampler")
    training["dataset"] = {**config["Eval"]["dataset"]}
    training["loader"].update(batch_size_per_card=8, num_workers=0, drop_last=False)
    config["Eval"]["loader"].update(batch_size_per_card=8, num_workers=0)
    dictionary = set((source.parents[3] / "ppocr/utils/dict/ppocrv5_dict.txt")
                     .read_text(encoding="utf-8").splitlines()) | {" "}
    for section, split in (("Train", "train"), ("Eval", "validation")):
        directory = dataset / split
        labels = directory / "rec_labels.txt"
        for line in labels.read_text(encoding="utf-8").splitlines():
            crop, label = line.split("\t", 1)
            if (not (directory / crop).is_file() or
                    len(label) > config["Global"]["max_text_length"] or
                    set(label) - dictionary):
                raise ValueError(f"Unsupported recognition sample: {crop} {label}")
        config[section]["dataset"].update(data_dir=str(directory), label_file_list=[str(labels)])
    output.mkdir(parents=True, exist_ok=False)
    (output / "rec.yml").write_text(yaml.safe_dump(config, sort_keys=False, allow_unicode=True),
                                   encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paddleocr_source", type=Path)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("checkpoint", type=Path)
    parser.add_argument("output_dir", type=Path)
    args = parser.parse_args()
    configure(args.paddleocr_source.resolve() / "configs/rec/PP-OCRv5/PP-OCRv5_mobile_rec.yml",
              args.dataset.resolve(), args.checkpoint.resolve(), args.output_dir.resolve())
