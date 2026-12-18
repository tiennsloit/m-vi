"""Checks that NCCL works on this PC: one small all-reduce across the GPUs (run by torchrun)."""
import os

import torch
import torch.distributed as dist

rank = int(os.environ["LOCAL_RANK"])
torch.cuda.set_device(rank)
dist.init_process_group("nccl")
x = torch.ones(1024, device="cuda") * (rank + 1)
dist.all_reduce(x)
torch.cuda.synchronize()
assert x[0].item() == sum(range(1, int(os.environ["WORLD_SIZE"]) + 1))
dist.destroy_process_group()
