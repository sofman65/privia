-- Runs once, on first container start.
-- A separate database for the test suite so tests never touch dev data.
CREATE DATABASE privia_test OWNER privia;
