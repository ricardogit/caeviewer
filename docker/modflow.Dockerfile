# MODFLOW 6 (mf6) from conda-forge, FASE 10.8 contrast of the Darcy module:
#   docker build -t caeviewer-mf6 -f docker/modflow.Dockerfile .
FROM mambaorg/micromamba:1.5.8
RUN micromamba install -y -n base -c conda-forge modflow6 && micromamba clean -a -y
WORKDIR /work
