CMAKE_MINIMUM_REQUIRED(VERSION 3.24)

# include the CTest framework
include(CTest)

INCLUDE_DIRECTORIES(
    ${CLIPPER2_INCLUDE_DIR}
    ${CodeEli_INCLUDE_DIRS}
    ${CPPTEST_INCLUDE_DIR}
    ${CPPTEST_INCLUDE_DIRS}
    ${DELABELLA_INCLUDE_DIR}
    ${FLTK_INCLUDE_DIR}
    ${GEOM_API_INCLUDE_DIR}
    ${GEOM_CORE_INCLUDE_DIR}
    ${GUI_AND_DRAW_INCLUDE_DIR}
    ${LIBIGES_INCLUDE_DIR}
    ${LIBXML2_INCLUDE_DIR}
    ${LOAD_JPG_INCLUDE_DIR}
    ${NANOFLANN_INCLUDE_DIR}
    ${STEPCODE_INCLUDE_DIR}
    ${TRIANGLE_INCLUDE_DIR}
    ${UTIL_INCLUDE_DIR}
    ${UTIL_API_INCLUDE_DIR}
    ${XMLVSP_INCLUDE_DIR}
    ${VSP_SOURCE_DIR}
 )

IF( NOT VSP_NO_GRAPHICS )

    SET( VSP_WIN32_RESOURCES )
    IF( WIN32 )
        SET( VSP_WIN32_RESOURCES vsp.rc )
    ENDIF()

    ADD_EXECUTABLE(vsp
    common.cpp
    main.cpp
    common.h
    main.h.in
    ${VSP_WIN32_RESOURCES}
    )

    set_target_properties( vsp PROPERTIES COMPILE_FLAGS "-DVSP_USE_FLTK=1")

    target_link_libraries( vsp Eigen3::Eigen )

    TARGET_LINK_LIBRARIES(vsp
        ${VSP_G_LIBRARIES_CORE_FIRST}
    )

    INSTALL( TARGETS vsp RUNTIME DESTINATION . )

    ADD_EXECUTABLE(apitest_g
    apitest_main.cpp
    APITestSuite.cpp
    APITestSuiteMassProp.cpp
    APITestSuiteVSPAERO.cpp
    APITestSuiteParasiteDrag.cpp
    APITestSuiteCFDMesh.cpp
    ../vsp/main.h.in
    )

    set_target_properties( apitest_g PROPERTIES COMPILE_FLAGS "-DVSP_USE_FLTK=1")

    TARGET_LINK_LIBRARIES(apitest_g
        ${VSP_G_LIBRARIES_API_FIRST}
    )

#    INSTALL( TARGETS apitest_g RUNTIME DESTINATION . )

    IF( BUILD_TESTING )
        ADD_EXECUTABLE(gui_startup_options_tests GuiStartupOptionsTests.cpp)
        ADD_TEST(NAME GuiStartupOptionsTests COMMAND gui_startup_options_tests)
        ADD_EXECUTABLE(gui_text_boundary_tests
            ../gui_and_draw/tests/GuiTextBoundaryTests.cpp)
        TARGET_LINK_LIBRARIES(gui_text_boundary_tests PRIVATE
            Eigen3::Eigen ${VSP_G_LIBRARIES_API_FIRST})
        TARGET_INCLUDE_DIRECTORIES(gui_text_boundary_tests PRIVATE
            "$<TARGET_PROPERTY:gui_and_draw,INCLUDE_DIRECTORIES>")
        TARGET_COMPILE_DEFINITIONS(gui_text_boundary_tests PRIVATE
            GUI_TEXT_TEST_DATA_DIR="${VSP_SOURCE_DIR}/gui_and_draw/tests/data")
        ADD_TEST(NAME GuiTextBoundaryTests COMMAND gui_text_boundary_tests)
        ADD_EXECUTABLE(gui_navigation_tests
            ../gui_and_draw/tests/GuiNavigationTests.cpp)
        TARGET_LINK_LIBRARIES(gui_navigation_tests PRIVATE
            Eigen3::Eigen ${VSP_G_LIBRARIES_API_FIRST})
        TARGET_INCLUDE_DIRECTORIES(gui_navigation_tests PRIVATE
            "$<TARGET_PROPERTY:gui_and_draw,INCLUDE_DIRECTORIES>")
        TARGET_COMPILE_DEFINITIONS(gui_navigation_tests PRIVATE
            GUI_NAVIGATION_CATALOG="${VSP_SOURCE_DIR}/locale/zh_CN.tsv"
            GUI_NAVIGATION_OUTPUT_DIR="${CMAKE_CURRENT_BINARY_DIR}/navigation-work")
        ADD_TEST(NAME GuiNavigationTests COMMAND gui_navigation_tests)
        ADD_TEST(NAME GuiNavigationAsciiPathsTests COMMAND gui_navigation_tests --ascii-paths)
        ADD_EXECUTABLE(gui_priority_window_tests
            ../gui_and_draw/tests/GuiPriorityWindowTests.cpp)
        TARGET_LINK_LIBRARIES(gui_priority_window_tests PRIVATE
            Eigen3::Eigen ${VSP_G_LIBRARIES_API_FIRST})
        TARGET_INCLUDE_DIRECTORIES(gui_priority_window_tests PRIVATE
            "$<TARGET_PROPERTY:gui_and_draw,INCLUDE_DIRECTORIES>")
        TARGET_COMPILE_DEFINITIONS(gui_priority_window_tests PRIVATE
            GUI_PRIORITY_CATALOG="${VSP_SOURCE_DIR}/locale/zh_CN.tsv"
            GUI_PRIORITY_COLLISION_CATALOG="${VSP_SOURCE_DIR}/gui_and_draw/tests/data/priority-collisions.tsv"
            GUI_PRIORITY_OUTPUT_DIR="${CMAKE_CURRENT_BINARY_DIR}/priority-window-renders")
        ADD_TEST(NAME GuiPriorityWindowTests COMMAND gui_priority_window_tests)
        IF(WIN32)
            FOREACH(SCALE IN ITEMS 100 125 150 200)
                FOREACH(FONT_MODE IN ITEMS default arial)
                    ADD_TEST(NAME GuiPriorityWindowScale${SCALE}_${FONT_MODE}
                        COMMAND gui_priority_window_tests ${SCALE} ${FONT_MODE})
                ENDFOREACH()
            ENDFOREACH()
        ENDIF()
        ADD_EXECUTABLE(gui_geometry_localization_tests
            ../gui_and_draw/tests/GuiGeometryLocalizationTests.cpp)
        TARGET_LINK_LIBRARIES(gui_geometry_localization_tests PRIVATE
            Eigen3::Eigen ${VSP_G_LIBRARIES_API_FIRST})
        TARGET_INCLUDE_DIRECTORIES(gui_geometry_localization_tests PRIVATE
            "$<TARGET_PROPERTY:gui_and_draw,INCLUDE_DIRECTORIES>")
        TARGET_COMPILE_DEFINITIONS(gui_geometry_localization_tests PRIVATE
            GEOMETRY_CATALOG="${VSP_SOURCE_DIR}/locale/zh_CN.tsv"
            GEOMETRY_OUTPUT_DIR="${CMAKE_CURRENT_BINARY_DIR}/geometry-localization-renders")
        ADD_TEST(NAME GuiGeometryLocalizationTests COMMAND gui_geometry_localization_tests)
        ADD_EXECUTABLE(gui_analysis_localization_tests
            ../gui_and_draw/tests/GuiAnalysisLocalizationTests.cpp)
        TARGET_LINK_LIBRARIES(gui_analysis_localization_tests PRIVATE
            Eigen3::Eigen ${VSP_G_LIBRARIES_API_FIRST})
        TARGET_INCLUDE_DIRECTORIES(gui_analysis_localization_tests PRIVATE
            "$<TARGET_PROPERTY:gui_and_draw,INCLUDE_DIRECTORIES>")
        TARGET_COMPILE_DEFINITIONS(gui_analysis_localization_tests PRIVATE
            ANALYSIS_CATALOG="${VSP_SOURCE_DIR}/locale/zh_CN.tsv"
            ANALYSIS_OUTPUT_DIR="${CMAKE_CURRENT_BINARY_DIR}/analysis-localization-renders")
        ADD_TEST(NAME GuiAnalysisLocalizationTests COMMAND gui_analysis_localization_tests)
    ENDIF()

ENDIF()

ADD_EXECUTABLE(apitest
apitest_main.cpp
APITestSuite.cpp
APITestSuiteMassProp.cpp
APITestSuiteVSPAERO.cpp
APITestSuiteParasiteDrag.cpp
APITestSuiteCFDMesh.cpp
../vsp/main.h.in
)

target_link_libraries( apitest Eigen3::Eigen )

TARGET_LINK_LIBRARIES(apitest
    ${VSP_LIBRARIES_API_FIRST}
)

IF( VSP_INSTALL_API_TEST )
    INSTALL( TARGETS apitest RUNTIME DESTINATION . )
ENDIF()

ADD_EXECUTABLE(vspscript
common.cpp
scriptonly_main.cpp
common.h
../vsp/main.h.in
)

target_link_libraries( vspscript Eigen3::Eigen )

TARGET_LINK_LIBRARIES(vspscript
    ${VSP_LIBRARIES_CORE_FIRST}
)

INSTALL( TARGETS vspscript RUNTIME DESTINATION . )
