FROM golang:1.27.3 AS build
RUN apt-get update && apt-get install -y protobuf-compiler make && go install google.golang.org/protobuf/cmd/protoc-gen-go@v1.36.10
WORKDIR /src
COPY cogs/wowsims.lock /tmp/wowsims.lock
RUN read -r tag sha rules < /tmp/wowsims.lock && git clone --depth 1 --branch "$tag" https://github.com/wowsims/forever.git . && test "$(git rev-parse HEAD)" = "$sha"
RUN make sim/core/proto/api.pb.go
COPY sims/main.go sims/presets.go sims/survival.go ./cmd/ogre/
RUN CGO_ENABLED=0 go build -tags=with_db -o /engine ./cmd/ogre
RUN /engine catalog

FROM python:3.13-slim

WORKDIR /app
COPY --from=build /engine /engine
COPY --from=build /presets.json /presets.json

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY rollogre.py .
COPY cogs ./cogs
COPY hyped_ogre ./hyped_ogre
COPY assets ./assets
COPY web ./web

RUN useradd --create-home --uid 1000 diceman \
    && chown -R diceman:diceman /app

USER diceman
COPY sims/smoke.py /app/smoke.py
RUN python /app/smoke.py

CMD ["python", "rollogre.py"]
