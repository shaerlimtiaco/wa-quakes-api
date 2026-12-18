# The recipe for the API image.

# Start from an official, small Python image.
FROM python:3.12-slim

# Everything below happens in /app inside the image.
WORKDIR /app

# Copy only what the API needs (secrets, tests and Git history stay out; see .dockerignore).
COPY pyproject.toml ./
COPY src ./src

# Install the package and its dependencies into the image.
RUN pip install --no-cache-dir .

# Run as a regular user, not root, so a bug in the app can't change the whole container.
RUN useradd --create-home appuser
USER appuser

# The API listens on port 8000.
EXPOSE 8000

# Start the API. 0.0.0.0 means "accept connections from outside this container".
CMD ["uvicorn", "quakes_api.app:app", "--host", "0.0.0.0", "--port", "8000"]
