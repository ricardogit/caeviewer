# OpenTELEMAC (telemac2d + waqtel) from conda-forge, FASE 10.8 contrast of the shallow-water module:
#   docker build -t caeviewer-telemac -f docker/telemac.Dockerfile .
FROM mambaorg/micromamba:1.5.8
RUN micromamba install -y -n base -c conda-forge opentelemac && micromamba clean -a -y
# the conda build ships libwaqtel but not its dictionary in <build>/dictionaries ("Unable to find waqtel dictionary")
RUN cp /opt/conda/opentelemac/sources/waqtel/waqtel.dico /opt/conda/opentelemac/dictionaries/
ENV OMPI_ALLOW_RUN_AS_ROOT=1 OMPI_ALLOW_RUN_AS_ROOT_CONFIRM=1 LD_LIBRARY_PATH=/opt/conda/lib
WORKDIR /work
