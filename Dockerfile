FROM python:3.13-slim

WORKDIR /app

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

# Archive verified UTC days before pruning raw market history.
ENV OGRE_MARKET_DETAIL_DAYS=14

CMD ["python", "rollogre.py"]