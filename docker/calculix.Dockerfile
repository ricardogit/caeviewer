# CalculiX (ccx) from conda-forge, for validate_calculix.py:  docker build -t caeviewer-ccx -f docker/calculix.Dockerfile .
FROM mambaorg/micromamba:1.5.8
RUN micromamba install -y -n base -c conda-forge calculix && micromamba clean -a -y
WORKDIR /work
