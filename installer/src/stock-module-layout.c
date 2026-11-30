// SPDX-License-Identifier: GPL-2.0-only
/* Check the module descriptor layout of an OEM ELF before loading the park helper. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define ELF_HEADER_SIZE 64U
#define SECTION_SIZE 64U
#define MAX_MODULE_SIZE (8U * 1024U * 1024U)
#define MODULE_SIZE 0x300U
#define NAME_OFFSET 0x18U
#define INIT_OFFSET 0x150U
#define EXIT_OFFSET 0x2e0U
#define RELA_SIZE 24U
#define R_AARCH64_ABS64 257U

static uint64_t le(const unsigned char *data, unsigned int width)
{
	uint64_t value = 0;

	while (width)
		value = (value << 8) | data[--width];
	return value;
}

static int in_file(uint64_t offset, uint64_t length, size_t size)
{
	return offset <= size && length <= size - offset;
}

static const unsigned char *section_data(const unsigned char *data, size_t size,
					 const unsigned char *section)
{
	uint64_t offset = le(section + 24, 8);
	uint64_t length = le(section + 32, 8);

	return in_file(offset, length, size) ? data + offset : NULL;
}

static int check_layout(const unsigned char *data, size_t size, const char *module)
{
	static const char modinfo_vermagic[] = "vermagic=5.4.196 SMP mod_unload aarch64";
	const unsigned char *table, *names, *descriptor = NULL, *relocations = NULL;
	const unsigned char *modinfo = NULL;
	uint64_t table_offset, name_size, modinfo_size = 0;
	unsigned int count, name_index, descriptor_index = 0;
	unsigned int i, init = 0, exit = 0, vermagic = 0;
	size_t module_length = strlen(module) + 1;

	if (size < ELF_HEADER_SIZE || memcmp(data, "\177ELF\2\1\1", 7) ||
	    le(data + 16, 2) != 1 || le(data + 18, 2) != 183 || module_length > 56)
		return 0;
	table_offset = le(data + 40, 8);
	count = (unsigned int)le(data + 60, 2);
	name_index = (unsigned int)le(data + 62, 2);
	if (le(data + 58, 2) != SECTION_SIZE || !name_index || name_index >= count ||
	    !in_file(table_offset, (uint64_t)count * SECTION_SIZE, size))
		return 0;

	table = data + table_offset;
	names = section_data(data, size, table + name_index * SECTION_SIZE);
	name_size = le(table + name_index * SECTION_SIZE + 32, 8);
	if (!names)
		return 0;
	for (i = 1; i < count; i++) {
		const unsigned char *section = table + i * SECTION_SIZE;
		uint64_t name_offset = le(section, 4);
		const char *name;

		if (name_offset >= name_size || !memchr(names + name_offset, 0, name_size - name_offset))
			return 0;
		name = (const char *)names + name_offset;
		if (!strcmp(name, ".gnu.linkonce.this_module")) {
			if (descriptor || le(section + 4, 4) != 1 || le(section + 32, 8) != MODULE_SIZE ||
			    le(section + 48, 8) != 64)
				return 0;
			descriptor = section_data(data, size, section);
			if (!descriptor || memcmp(descriptor + NAME_OFFSET, module, module_length))
				return 0;
			descriptor_index = i;
		} else if (!strcmp(name, ".rela.gnu.linkonce.this_module")) {
			if (relocations || le(section + 4, 4) != 4 || le(section + 32, 8) != 2 * RELA_SIZE ||
			    le(section + 56, 8) != RELA_SIZE || !section_data(data, size, section))
				return 0;
			relocations = section;
		} else if (!strcmp(name, ".modinfo")) {
			if (modinfo || le(section + 4, 4) != 1)
				return 0;
			modinfo = section_data(data, size, section);
			if (!modinfo)
				return 0;
			modinfo_size = le(section + 32, 8);
		}
	}
	if (!descriptor || !relocations || le(relocations + 44, 4) != descriptor_index || !modinfo)
		return 0;
	for (i = 0; i < 2; i++) {
		const unsigned char *entry = data + le(relocations + 24, 8) + i * RELA_SIZE;
		uint64_t offset = le(entry, 8);

		if (le(entry + 8, 4) != R_AARCH64_ABS64 || !le(entry + 12, 4))
			return 0;
		init += offset == INIT_OFFSET;
		exit += offset == EXIT_OFFSET;
	}
	while (modinfo_size) {
		const unsigned char *end = memchr(modinfo, 0, modinfo_size);
		size_t length;

		if (!end)
			return 0;
		length = end - modinfo + 1;
		if (length > 9 && !memcmp(modinfo, "vermagic=", 9)) {
			if (strcmp((const char *)modinfo, modinfo_vermagic))
				return 0;
			vermagic++;
		}
		modinfo += length;
		modinfo_size -= length;
	}
	return init == 1 && exit == 1 && vermagic == 1;
}

int main(int argc, char **argv)
{
	unsigned char *data = NULL;
	FILE *file;
	long length;
	int valid = 0;

	if (argc != 3) {
		fprintf(stderr, "usage: stock-module-layout FILE MODULE_NAME\n");
		return 2;
	}
	file = fopen(argv[1], "rb");
	if (file) {
		if (!fseek(file, 0, SEEK_END) && (length = ftell(file)) > 0 &&
		    length <= MAX_MODULE_SIZE && !fseek(file, 0, SEEK_SET)) {
			data = malloc((size_t)length);
			if (data && fread(data, 1, (size_t)length, file) == (size_t)length)
				valid = check_layout(data, (size_t)length, argv[2]);
		}
		fclose(file);
	}
	free(data);
	if (!valid)
		fprintf(stderr, "Unsupported stock module layout: %s\n", argv[1]);
	return valid ? 0 : 1;
}
