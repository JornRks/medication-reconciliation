
# Contributing

This repository was developed as part of my CEN4010 final project at Florida Atlantic University.

## Getting Started

Follow the setup and configuration instructions in README.md before making changes to the project.

## Making Changes

- Create a separate branch for changes.
- Follow the existing architecture and coding style.
- Add or update tests when modifying functionality.
- Run the automated test suite before submitting changes.
- Document any changes to the system's behavior or limitations.

## Testing

Run the automated tests from the project directory:

```powershell
.venv\Scripts\python.exe -m unittest discover -v
```

## Data and Safety

Only synthetic patient records may be used for development and testing. Do not commit real patient information, passwords, credentials, or local database files.

Changes must preserve source traceability and psychiatrist authority over clinical decisions.

## Submitting Changes

Submit a pull request describing what was changed, why it was changed, and how it was tested.
