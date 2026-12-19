add_library(fv_accounts STATIC accounts.c backup.c backup_disk.c hpke.c)
target_include_directories(fv_accounts PUBLIC include ../fido/include)
target_link_libraries(fv_accounts PUBLIC fv_security)
target_compile_options(fv_accounts PRIVATE -Wall -Wextra -Werror -fstack-usage)
