#!/bin/sh
set -eu
cd "$(dirname "$0")"
export GOWORK=off GOENV=off GOPROXY=off GOSUMDB=off GOTOOLCHAIN=local CGO_ENABLED=0
go build -trimpath -buildvcs=false -o checker .
