# Code_Aster from conda-forge (FASE 11.11 contrast of a kernel run):
#   docker build -t caeviewer-aster -f docker/code_aster.Dockerfile .
FROM mambaorg/micromamba:1.5.8
RUN micromamba install -y -n base -c conda-forge code-aster && micromamba clean -a -y
WORKDIR /work
