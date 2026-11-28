# D-Flow FM (Delft3D FM Suite, Deltares, AGPL/GPL) for the shallow-water contrast (FASE 10.8, job dflowfm.solve).
#
# Built from Deltares' official sources (https://github.com/Deltares/Delft3D), commit
# 77a8f2306e0e94533d3b6eb78b8e20dddf84ca11 (2026-11-27), Intel oneAPI 2026 (ifx), configuration fm-suite.
# There is no public binary image: build the chain first (~2 h, ~25 GB of intermediate images), from a clone with
# LF line endings (git config core.autocrlf input):
#
#   cd Delft3D
#   docker build . -f ci/dockerfiles/linux/buildtools.Dockerfile -t localhost/buildtools:oneapi-2026 \
#     --build-arg BASE_IMAGE_URL=almalinux:8 --build-arg INTEL_ONEAPI_VERSION=2026
#   docker build . -f ci/dockerfiles/linux/third-party-libs.Dockerfile -t localhost/third-party-libs:oneapi-2026-ifx-Release \
#     --build-arg BUILDTOOLS_IMAGE_URL=localhost/buildtools --build-arg INTEL_ONEAPI_VERSION=2026 \
#     --build-arg INTEL_FORTRAN_COMPILER=ifx --build-arg DEBUG=0
#   docker build . -f doc/delft3d.Dockerfile -t localhost/delft3d-fm:2026 \
#     --build-arg THIRDPARTYLIBS_IMAGE_URL=localhost/third-party-libs --build-arg INTEL_ONEAPI_VERSION=2026 \
#     --build-arg INTEL_FORTRAN_COMPILER=ifx --build-arg CONFIGURATION=fm-suite --build-arg BASE_IMAGE_URL=almalinux:8
#
# (with little memory, export CMAKE_BUILD_PARALLEL_LEVEL=3 inside the RUN step of the last one: ifx at 8 jobs ran the
# Docker VM out of memory). Then, from this repository:
#
#   docker build -t caeviewer-dflowfm -f docker/dflowfm.Dockerfile docker
#
# The adapter runs: docker run --rm -v <case>:/work -w /work caeviewer-dflowfm dflowfm --autostartstop fm.mdu
ARG DELFT3D_IMAGE=localhost/delft3d-fm:2026
FROM ${DELFT3D_IMAGE}

ENV PATH=/delft3d/bin:${PATH} \
    LD_LIBRARY_PATH=/delft3d/lib \
    OMP_NUM_THREADS=1
WORKDIR /work
CMD ["dflowfm", "--version"]
