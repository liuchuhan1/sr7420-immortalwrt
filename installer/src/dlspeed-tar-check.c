// SPDX-License-Identifier: GPL-2.0-or-later
/* Validate a bounded stock dlspeed archive before extracting it as root. */
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define BLOCK 512U
#define MAX_ARCHIVE (8U * 1024 * 1024)
#define MAX_ENTRIES 128U
#define PATH_SIZE 257U

static struct {
	char path[PATH_SIZE];
	int directory;
} entries[MAX_ENTRIES];

static int all_zero(const unsigned char *p, size_t size)
{
	while (size--)
		if (*p++ != 0)
			return 0;
	return 1;
}

static int octal(const unsigned char *p, size_t size, unsigned *value)
{
	unsigned result = 0;

	while (size && *p == ' ')
		++p, --size;
	if (!size || *p < '0' || *p > '7')
		return 0;
	while (size && *p >= '0' && *p <= '7') {
		if (result > MAX_ARCHIVE / 8)
			return 0;
		result = result * 8 + (*p++ - '0');
		--size;
	}
	while (size--) {
		if (*p != ' ' && *p != 0)
			return 0;
		++p;
	}
	*value = result;
	return 1;
}

static int safe_path(char *path, int directory)
{
	char *part = path;
	size_t length = strlen(path);

	if (directory && length && path[length - 1] == '/')
		path[length - 1] = '\0';
	if (!strcmp(path, "dlspeed_rt"))
		return directory;
	if (strncmp(path, "dlspeed_rt/", 11))
		return 0;
	for (char *p = path;; ++p) {
		unsigned char ch = *p;

		if (ch == '/' || !ch) {
			size_t n = p - part;

			if (!n || (n == 1 && part[0] == '.') ||
			    (n == 2 && !memcmp(part, "..", 2)))
				return 0;
			if (!ch)
				return 1;
			part = p + 1;
		} else if (!((ch >= 'a' && ch <= 'z') ||
			     (ch >= 'A' && ch <= 'Z') ||
			     (ch >= '0' && ch <= '9') ||
			     ch == '.' || ch == '_' || ch == '-')) {
			return 0;
		}
	}
}

static int path_conflict(const char *file, const char *other)
{
	size_t length = strlen(file);

	return !strncmp(file, other, length) && other[length] == '/';
}

static int check_archive(FILE *archive)
{
	unsigned char header[BLOCK];
	unsigned blocks = 0, count = 0, has_monitor = 0, end_blocks = 0;
	size_t bytes;

	while ((bytes = fread(header, 1, sizeof(header), archive)) == sizeof(header)) {
		unsigned sum = 0, expected, size, mode, data_blocks;
		unsigned prefix_length = 0, name_length;
		int directory;
		char *path;

		if (++blocks > MAX_ARCHIVE / BLOCK)
			return 0;
		if (all_zero(header, sizeof(header))) {
			++end_blocks;
			continue;
		}
		if (end_blocks || count == MAX_ENTRIES)
			return 0;
		for (unsigned i = 0; i < BLOCK; ++i)
			sum += i >= 148 && i < 156 ? ' ' : header[i];
		if (!octal(header + 148, 8, &expected) || sum != expected ||
		    !octal(header + 124, 12, &size) || size > MAX_ARCHIVE ||
		    !octal(header + 100, 8, &mode) || mode > 0777 ||
		    !all_zero(header + 157, 100))
			return 0;
		directory = header[156] == '5';
		if (directory ? size != 0 : (header[156] != '0' && header[156] != 0))
			return 0;

		/* POSIX ustar uses a prefix. Old GNU tar uses these bytes for metadata. */
		if (!memcmp(header + 257, "ustar\0" "00", 8))
			prefix_length = (unsigned)strnlen((const char *)header + 345, 155);
		else if (memcmp(header + 257, "ustar  \0", 8) && !all_zero(header + 257, 8))
			return 0;
		name_length = (unsigned)strnlen((const char *)header, 100);
		if (!name_length)
			return 0;
		path = entries[count].path;
		if (prefix_length) {
			memcpy(path, header + 345, prefix_length);
			path[prefix_length++] = '/';
		}
		memcpy(path + prefix_length, header, name_length);
		path[prefix_length + name_length] = '\0';
		if (!safe_path(path, directory))
			return 0;
		for (unsigned i = 0; i < count; ++i) {
			const char *prior = entries[i].path;

			if (!strcmp(prior, path) ||
			    (!directory && path_conflict(path, prior)) ||
			    (!entries[i].directory && path_conflict(prior, path)))
				return 0;
		}
		entries[count++].directory = directory;
		if (!directory && !strcmp(path, "dlspeed_rt/dlspeed_monitor.sh"))
			has_monitor = size != 0;

		data_blocks = (size + BLOCK - 1) / BLOCK;
		if (data_blocks > MAX_ARCHIVE / BLOCK - blocks)
			return 0;
		blocks += data_blocks;
		while (data_blocks--)
			if (fread(header, 1, sizeof(header), archive) != sizeof(header))
				return 0;
	}
	return bytes == 0 && !ferror(archive) && feof(archive) && has_monitor && end_blocks >= 2;
}

int main(int argc, char **argv)
{
	FILE *archive;
	int valid;

	if (argc != 2) {
		fprintf(stderr, "Usage: %s UNCOMPRESSED_TAR\n", argv[0]);
		return 2;
	}
	archive = fopen(argv[1], "rb");
	if (!archive) {
		perror(argv[1]);
		return 1;
	}
	valid = check_archive(archive);
	fclose(archive);
	if (!valid)
		fprintf(stderr, "Unsupported or unsafe dlspeed tar archive\n");
	return valid ? 0 : 1;
}
